"""Session = working memory for one conversation + the assistant's observable state."""

from __future__ import annotations

import uuid
from enum import StrEnum

from jarvis.events import EventBus, EventType
from jarvis.providers.llm.base import Message


class SessionState(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    EXECUTING = "executing"
    SPEAKING = "speaking"
    WAITING_CONFIRMATION = "waiting_confirmation"
    ERROR = "error"


def _is_turn_start(msg: Message) -> bool:
    return msg.role == "user" and not msg.tool_outcomes


def _size(msg: Message) -> int:
    return (len(msg.text) + sum(len(o.content) for o in msg.tool_outcomes)
            + sum(len(str(c.input)) + len(c.name) for c in msg.tool_calls))


class Session:
    def __init__(self, bus: EventBus, session_id: str | None = None) -> None:
        self.id = session_id or uuid.uuid4().hex[:12]
        self.bus = bus
        self.messages: list[Message] = []
        self.state = SessionState.IDLE

    def set_state(self, state: SessionState) -> None:
        if state is not self.state:
            previous, self.state = self.state, state
            self.bus.emit(EventType.STATE_CHANGED, self.id, state=state.value, previous=previous.value)

    def append(self, msg: Message) -> None:
        self.messages.append(msg)

    def clear(self) -> None:
        """Forget the working memory (long-term memory lives in the vault and is unaffected)."""
        self.messages = []
        self.id = uuid.uuid4().hex[:12]

    def rollback(self, length: int) -> None:
        """Drop messages added by a turn that failed before completing (never sent successfully)."""
        del self.messages[length:]

    def window(self, max_turns: int, max_chars: int | None = None) -> tuple[list[Message], bool]:
        """Return the most recent turns that fit both limits, and whether anything was dropped.

        Cuts only on user-text messages so tool_use/tool_result pairs stay intact. The current turn is
        always kept, even if it alone exceeds `max_chars`.
        """
        starts = [i for i, m in enumerate(self.messages) if _is_turn_start(m)]
        if not starts:
            return list(self.messages), False
        keep = starts[-max_turns:] if max_turns > 0 else starts[-1:]
        cut = keep[0]
        if max_chars is not None:
            for start in keep:
                cut = start
                if sum(_size(m) for m in self.messages[start:]) <= max_chars:
                    break
        return self.messages[cut:], cut > 0
