"""Synchronous in-process event bus.

Deliberately tiny: it decouples the agent from UI/voice/logging observers. Not event sourcing.
A failing subscriber is logged and never breaks the publisher.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

logger = logging.getLogger("jarvis.events")


class EventType(StrEnum):
    USER_INPUT = "user_input"
    STATE_CHANGED = "state_changed"
    AGENT_STARTED = "agent_started"
    AGENT_FINISHED = "agent_finished"
    LLM_CALLED = "llm_called"
    CONTEXT_RETRIEVED = "context_retrieved"
    TOOL_CALLED = "tool_called"
    TOOL_FINISHED = "tool_finished"
    CONFIRMATION_REQUESTED = "confirmation_requested"
    MEMORY_CREATED = "memory_created"
    RESPONSE_STARTED = "response_started"
    VOICE_STARTED = "voice_started"
    VOICE_TRANSCRIBED = "voice_transcribed"
    TTS_STARTED = "tts_started"
    TTS_FINISHED = "tts_finished"
    NOTIFICATION = "notification"
    ERROR = "error"


@dataclass(frozen=True)
class Event:
    type: EventType
    data: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None
    ts: datetime = field(default_factory=lambda: datetime.now(UTC))


Handler = Callable[[Event], None]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[EventType | None, list[Handler]] = defaultdict(list)

    def subscribe(self, handler: Handler, event_type: EventType | None = None) -> None:
        """Subscribe to one event type, or to all events when `event_type` is None."""
        self._handlers[event_type].append(handler)

    def publish(self, event: Event) -> None:
        for handler in (*self._handlers[event.type], *self._handlers[None]):
            try:
                handler(event)
            except Exception:
                logger.exception("event handler failed", extra={"fields": {"event": event.type}})

    def emit(self, event_type: EventType, session_id: str | None = None, **data: Any) -> None:
        self.publish(Event(event_type, data, session_id))
