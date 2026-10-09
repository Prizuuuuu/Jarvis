"""Tool registry + the single execution gate (validate → permission → confirm → run → audit)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from pydantic import ValidationError

from jarvis.errors import JarvisError
from jarvis.events import EventBus, EventType
from jarvis.i18n import t
from jarvis.permissions import Decision, PermissionManager
from jarvis.tools.base import Tool, ToolContext, ToolResult

audit = logging.getLogger("jarvis.audit")
logger = logging.getLogger("jarvis.tools")

# (tool, validated_input, summary) -> user approved?
Confirmer = Callable[[Tool, Any, str], bool]

MAX_TOOL_OUTPUT_CHARS = 12_000


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool name: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return sorted(self._tools.values(), key=lambda tool: tool.name)


class ToolExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        permissions: PermissionManager,
        context: ToolContext,
        bus: EventBus,
        confirmer: Confirmer | None = None,
        lang: str = "es",
    ) -> None:
        self.registry = registry
        self.permissions = permissions
        self.context = context
        self.bus = bus
        self.confirmer = confirmer
        self.lang = lang
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="jarvis-tool")

    def execute(self, name: str, raw_input: dict[str, Any]) -> ToolResult:
        start = time.perf_counter()
        tool = self.registry.get(name)
        if tool is None:
            return self._finish(name, None, "unknown", ToolResult.failure(t("tool.unknown", self.lang)), start)

        try:
            parsed = tool.input_model.model_validate(raw_input)
        except ValidationError as exc:
            detail = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            result = ToolResult.failure(t("tool.invalid_input", self.lang, detail=detail))
            return self._finish(name, tool, "invalid_input", result, start, raw_input)

        decision = self.permissions.decide(tool)
        if decision is Decision.DENY:
            result = ToolResult.failure(t("tool.denied_policy", self.lang))
            return self._finish(name, tool, "denied_policy", result, start, raw_input)
        if decision is Decision.ASK:
            summary = tool.summarize(parsed) if tool.summarize else name
            self.bus.emit(EventType.CONFIRMATION_REQUESTED, self.context.session_id, tool=name, summary=summary)
            # No confirmer (non-interactive) means nobody can approve: fail closed.
            approved = bool(self.confirmer and self.confirmer(tool, parsed, summary))
            if not approved:
                result = ToolResult.failure(t("tool.denied_user", self.lang))
                return self._finish(name, tool, "denied_user", result, start, raw_input)

        self.bus.emit(EventType.TOOL_CALLED, self.context.session_id, tool=name, risk=tool.risk.value)
        future = self._pool.submit(tool.handler, parsed, self.context)
        try:
            result = future.result(timeout=tool.timeout_seconds)
        except FutureTimeout:
            # The worker thread can't be killed; handlers must be safe to abandon.
            result = ToolResult.failure(t("tool.timeout", self.lang, seconds=tool.timeout_seconds))
            return self._finish(name, tool, "timeout", result, start, raw_input)
        except JarvisError as exc:
            logger.warning("tool error", extra={"fields": {"tool": name, "code": exc.code, "detail": exc.detail}})
            result = ToolResult.failure(t(exc.code, self.lang))
            return self._finish(name, tool, "error", result, start, raw_input)
        except Exception:
            logger.exception("tool crashed", extra={"fields": {"tool": name}})
            result = ToolResult.failure(t("error.tool", self.lang))
            return self._finish(name, tool, "error", result, start, raw_input)

        if len(result.content) > MAX_TOOL_OUTPUT_CHARS:
            result = result.model_copy(
                update={"content": result.content[:MAX_TOOL_OUTPUT_CHARS] + "\n[...truncated]"}
            )
        return self._finish(name, tool, "ok" if result.ok else "failed", result, start, raw_input)

    def _finish(
        self,
        name: str,
        tool: Tool | None,
        outcome: str,
        result: ToolResult,
        start: float,
        raw_input: dict[str, Any] | None = None,
    ) -> ToolResult:
        latency_ms = round((time.perf_counter() - start) * 1000, 1)
        args: Any = None
        if raw_input is not None:
            args = raw_input if (tool and tool.log_arguments) else sorted(raw_input)
        audit.info(
            "tool_execution",
            extra={"fields": {
                "session": self.context.session_id,
                "tool": name,
                "risk": tool.risk.value if tool else None,
                "outcome": outcome,
                "args": args,
                "latency_ms": latency_ms,
                "output_chars": len(result.content),
            }},
        )
        self.bus.emit(
            EventType.TOOL_FINISHED, self.context.session_id,
            tool=name, outcome=outcome, latency_ms=latency_ms,
        )
        return result
