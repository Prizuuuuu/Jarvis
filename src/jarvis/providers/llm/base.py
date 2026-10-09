"""Provider-neutral LLM interface. The agent core only depends on this module."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class StopReason(StrEnum):
    END = "end"
    TOOL_USE = "tool_use"
    MAX_TOKENS = "max_tokens"
    REFUSAL = "refusal"
    PAUSE = "pause"          # provider wants the same turn re-sent to continue


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class ToolOutcome:
    call_id: str
    content: str
    is_error: bool = False


@dataclass
class Message:
    """One conversation message.

    `raw` holds the provider's native assistant content so it can be replayed byte-for-byte
    (required for prompt caching and for providers that bind reasoning blocks to the prefix).
    """

    role: str                                   # "user" | "assistant"
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_outcomes: list[ToolOutcome] = field(default_factory=list)
    raw: Any = None


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    stop: StopReason
    model: str
    usage: Usage = Usage()
    raw: Any = None

    def as_message(self) -> Message:
        return Message(role="assistant", text=self.text, tool_calls=list(self.tool_calls), raw=self.raw)


TextCallback = Callable[[str], None]


class LLMProvider(Protocol):
    name: str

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
        """Run one model call.

        `history_rewritten` tells the provider that older turns were dropped, so any
        prefix-bound artifacts (e.g. reasoning blocks) in replayed messages must be stripped.
        `on_text` receives answer text as it is generated (streaming providers) or once at the end.
        The callback may raise to abort generation (used for cancellation / barge-in).
        """
        ...

    def health(self) -> tuple[bool, str]:
        """Cheap readiness check. May contact a local service; must never call a paid/remote API."""
        ...
