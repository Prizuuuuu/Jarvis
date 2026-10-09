"""Agent loop: input → (context) → model ↔ tools → response.

The loop owns orchestration only. Reasoning lives in the LLMProvider, side effects in tools behind
the ToolExecutor gate, and vault context comes from the ContextEngine.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from typing import TYPE_CHECKING

from jarvis.config import Config
from jarvis.core.session import Session, SessionState
from jarvis.events import EventBus, EventType
from jarvis.i18n import format_now, t
from jarvis.observability import Metrics
from jarvis.providers.llm.base import (
    LLMProvider,
    Message,
    StopReason,
    TextCallback,
    ToolOutcome,
    ToolSpec,
    Usage,
)
from jarvis.tools.registry import ToolExecutor, ToolRegistry

if TYPE_CHECKING:
    from jarvis.retrieval.context import ContextEngine, ContextPacket

logger = logging.getLogger("jarvis.agent")


def load_system_prompt(lang: str, name: str) -> str:
    base = resources.files("jarvis.prompts")
    path = base / lang / "system.md"
    if not path.is_file():
        path = base / "es" / "system.md"
    return path.read_text(encoding="utf-8").replace("{name}", name)


@dataclass
class AgentReply:
    text: str
    tools_used: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    stopped_early: bool = False
    cancelled: bool = False


class TurnCancelled(Exception):
    """Raised inside the turn when the user interrupts (stop button, barge-in)."""


class Agent:
    def __init__(
        self,
        config: Config,
        llm: LLMProvider,
        registry: ToolRegistry,
        executor: ToolExecutor,
        session: Session,
        bus: EventBus,
        metrics: Metrics | None = None,
        context_engine: ContextEngine | None = None,
    ) -> None:
        self.config = config
        self.llm = llm
        self.registry = registry
        self.executor = executor
        self.session = session
        self.bus = bus
        self.metrics = metrics or Metrics()
        self.context_engine = context_engine
        self.last_context: ContextPacket | None = None
        self.last_user_text = ""
        # True once data the user didn't type (notes, tool output) entered this turn. Tools that persist
        # things (memory) use it to refuse actions that could have been injected by that data.
        self.untrusted_in_turn = False
        self.lang = config.language
        # Frozen for the whole session: changing system or tools mid-session breaks prompt caching
        # and invalidates reasoning blocks. Per-turn context goes into the user message instead.
        self.system_prompt = load_system_prompt(self.lang, str(config.get("assistant.name", "JARVIS")))
        self.tool_specs = [
            ToolSpec(tool.name, tool.description, tool.input_schema()) for tool in registry.all()
        ]
        self.max_iterations = int(config.get("agent.max_tool_iterations", 8))
        self.history_turns = int(config.get("agent.history_turns", 12))
        self.history_chars = int(config.get("agent.history_chars", 14000))

    def context_for(self, user_text: str) -> str:
        """Per-turn context prepended to the user's message: time + only the vault data this turn needs."""
        if self.context_engine is None:
            return t("context.now", self.lang, now=format_now(datetime.now().astimezone(), self.lang))
        with self.metrics.timer("retrieval"):
            packet = self.context_engine.build(user_text)
        self.last_context = packet
        if packet.hits or packet.tasks:
            self.untrusted_in_turn = True
        self.bus.emit(
            EventType.CONTEXT_RETRIEVED, self.session.id, hits=len(packet.hits), tasks=packet.tasks,
            chars=packet.chars, latency_ms=packet.ms, paths=[h.path for h in packet.hits],
        )
        return packet.text

    def run(
        self,
        user_text: str,
        route: str = "default",
        on_text: TextCallback | None = None,
        cancel: threading.Event | None = None,
        channel: str = "text",
    ) -> AgentReply:
        """Run one user turn.

        `on_text` streams answer text as it is generated (voice/UI). Setting `cancel` stops the turn
        at the next streamed token or between steps; the partial answer is kept in history.
        `channel` ("text" | "voice") adds a per-turn style hint without touching the frozen system prompt.
        """
        sid = self.session.id
        self.bus.emit(EventType.USER_INPUT, sid, chars=len(user_text), channel=channel)
        self.bus.emit(EventType.AGENT_STARTED, sid, route=route)
        checkpoint = len(self.session.messages)
        self.last_user_text = user_text
        self.untrusted_in_turn = False
        context = self.context_for(user_text)
        if channel == "voice":
            context += "\n" + t("context.voice_mode", self.lang)
        self.session.append(Message(role="user", text=f"{context}\n\n{user_text}"))

        tools_used: list[str] = []
        totals = [0, 0, 0, 0]
        streamed: list[str] = []

        def emit_text(delta: str) -> None:
            if cancel is not None and cancel.is_set():
                raise TurnCancelled
            streamed.append(delta)
            if on_text is not None:
                on_text(delta)

        try:
            for _ in range(self.max_iterations):
                if cancel is not None and cancel.is_set():
                    raise TurnCancelled
                self.session.set_state(SessionState.THINKING)
                history, rewritten = self.session.window(self.history_turns, self.history_chars)
                start = time.perf_counter()
                streamed.clear()
                with self.metrics.timer("llm"):
                    response = self.llm.complete(
                        system=self.system_prompt, messages=history, tools=self.tool_specs,
                        route=route, history_rewritten=rewritten,
                        on_text=emit_text if (on_text is not None or cancel is not None) else None,
                    )
                u = response.usage
                for i, v in enumerate((u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens)):
                    totals[i] += v
                self.bus.emit(
                    EventType.LLM_CALLED, sid, model=response.model, stop=response.stop.value,
                    latency_ms=round((time.perf_counter() - start) * 1000, 1),
                    input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                    cache_read_tokens=u.cache_read_tokens,
                )

                if response.stop is StopReason.REFUSAL:
                    text = response.text or t("agent.refusal", self.lang)
                    self.session.append(Message(role="assistant", text=text))
                    return self._done(text, tools_used, totals)

                self.session.append(response.as_message())

                if response.stop is StopReason.PAUSE:
                    continue
                if response.stop is StopReason.TOOL_USE and response.tool_calls:
                    self.session.set_state(SessionState.EXECUTING)
                    outcomes = []
                    for call in response.tool_calls:
                        tools_used.append(call.name)
                        with self.metrics.timer(f"tool.{call.name}"):
                            result = self.executor.execute(call.name, call.input)
                        body = result.content if result.ok else (result.error or "error")
                        outcomes.append(ToolOutcome(call.id, body, is_error=not result.ok))
                        if result.ok and "<untrusted_data" in body:
                            self.untrusted_in_turn = True
                    # All results go back in a single user message.
                    self.session.append(Message(role="user", tool_outcomes=outcomes))
                    continue

                text = response.text
                if response.stop is StopReason.MAX_TOKENS:
                    text = f"{text}\n{t('agent.truncated', self.lang)}".strip()
                return self._done(text, tools_used, totals)

            text = t("agent.max_iterations", self.lang)
            self.session.append(Message(role="assistant", text=text))
            return self._done(text, tools_used, totals, stopped_early=True)
        except TurnCancelled:
            # Keep history well-formed: the last message must not be a dangling user/tool turn.
            partial = "".join(streamed).strip()
            text = f"{partial} […]" if partial else t("agent.cancelled", self.lang)
            if self.session.messages and self.session.messages[-1].role == "assistant" \
                    and self.session.messages[-1].tool_calls:
                calls = self.session.messages[-1].tool_calls
                self.session.append(Message(role="user", tool_outcomes=[
                    ToolOutcome(c.id, "cancelled by user", is_error=True) for c in calls]))
            self.session.append(Message(role="assistant", text=text))
            reply = self._done(text, tools_used, totals, stopped_early=True)
            reply.cancelled = True
            return reply
        except Exception as exc:
            self.session.rollback(checkpoint)
            self.session.set_state(SessionState.ERROR)
            self.bus.emit(EventType.ERROR, sid, error=type(exc).__name__)
            raise
        finally:
            if self.session.state is not SessionState.ERROR:
                self.session.set_state(SessionState.IDLE)

    def _done(self, text: str, tools_used: list[str], totals: list[int], stopped_early: bool = False) -> AgentReply:
        usage = Usage(*totals)
        self.metrics.incr("tokens.input", usage.input_tokens)
        self.metrics.incr("tokens.output", usage.output_tokens)
        self.bus.emit(EventType.AGENT_FINISHED, self.session.id, tools=tools_used, chars=len(text))
        return AgentReply(text=text, tools_used=tools_used, usage=usage, stopped_early=stopped_early)
