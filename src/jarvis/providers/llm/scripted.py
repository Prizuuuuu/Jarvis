"""Offline, deterministic LLM test double.

Used by tests (with an explicit script) and by `jarvis --provider scripted` to exercise the whole
agent/tool/permission pipeline without network or API spend. It is NOT a language model.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterable

from jarvis.providers.llm.base import LLMResponse, Message, StopReason, TextCallback, ToolCall, ToolSpec

Step = LLMResponse | Callable[[list[Message]], LLMResponse]


class ScriptedProvider:
    name = "scripted"

    def __init__(self, script: Iterable[Step] | None = None) -> None:
        self._script = list(script) if script is not None else None
        self._ids = itertools.count(1)
        self.calls: list[dict[str, object]] = []

    def health(self) -> tuple[bool, str]:
        return True, "offline test double (no real model)"

    def complete(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        route: str = "default",
        history_rewritten: bool = False,
        on_text: TextCallback | None = None,
    ) -> LLMResponse:
        self.calls.append({
            "system": system, "messages": list(messages), "tools": [t.name for t in tools],
            "route": route, "history_rewritten": history_rewritten,
        })
        if self._script is not None:
            if not self._script:
                raise AssertionError("ScriptedProvider script exhausted")
            step = self._script.pop(0)
            response = step(messages) if callable(step) else step
        else:
            response = self._demo(messages)
        if on_text and response.text:
            # Emit word by word so streaming consumers (TTS sentence splitter) get exercised.
            for word in response.text.split(" "):
                on_text(word + " ")
        return response

    def _demo(self, messages: list[Message]) -> LLMResponse:
        """Tiny rule-based behaviour for manual CLI smoke tests."""
        last = messages[-1]
        if last.tool_outcomes:
            body = "; ".join(o.content for o in last.tool_outcomes)
            return LLMResponse(f"[scripted] Resultado: {body}", [], StopReason.END, "scripted")
        text = last.text.lower()
        if any(w in text for w in ("hora", "fecha", "time", "date", "hoy")):
            call = ToolCall(id=f"call_{next(self._ids)}", name="get_current_time", input={})
            return LLMResponse("", [call], StopReason.TOOL_USE, "scripted")
        return LLMResponse(f"[scripted] Recibido: {last.text[:200]}", [], StopReason.END, "scripted")
