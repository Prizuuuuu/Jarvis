"""Calendar tools: read (iCal feed or Google) and, with Google Calendar, create/move/delete events."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from pydantic import Field

from jarvis.security.untrusted import wrap_untrusted
from jarvis.tools.base import RiskLevel, Tool, ToolContext, ToolInput, ToolResult
from jarvis.tools.registry import ToolRegistry


class CalendarInput(ToolInput):
    start: str | None = Field(default=None, description="First day, YYYY-MM-DD. Default: today.", max_length=10)
    days: int = Field(default=1, ge=1, le=31, description="How many days to list.")


class CreateEventInput(ToolInput):
    title: str = Field(min_length=1, max_length=200)
    start: str = Field(description="Local start 'YYYY-MM-DD HH:MM', or 'YYYY-MM-DD' for an all-day event.",
                       max_length=16)
    end: str | None = Field(default=None, description="Local end 'YYYY-MM-DD HH:MM'. Default: start + duration.",
                            max_length=16)
    duration_minutes: int = Field(default=60, ge=5, le=24 * 60)
    location: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=2000)


class MoveEventInput(ToolInput):
    id: str = Field(description="Event id from get_calendar.", max_length=200)
    start: str = Field(description="New local start 'YYYY-MM-DD HH:MM'.", max_length=16)
    duration_minutes: int = Field(default=60, ge=5, le=24 * 60)


class DeleteEventInput(ToolInput):
    id: str = Field(description="Event id from get_calendar.", max_length=200)
    title: str = Field(description="Title of the event (shown to the user when confirming).", max_length=200)


def _local(value: str) -> tuple[datetime, bool]:
    tz = datetime.now().astimezone().tzinfo
    value = value.strip().replace("T", " ")
    if len(value) == 10:
        d = date.fromisoformat(value)
        return datetime(d.year, d.month, d.day, tzinfo=tz), True
    return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=tz), False


def register_calendar_tools(registry: ToolRegistry, calendar: Any) -> None:
    writable = hasattr(calendar, "create_event")

    def _calendar(inp: CalendarInput, ctx: ToolContext) -> ToolResult:
        try:
            first = date.fromisoformat(inp.start) if inp.start else date.today()
        except ValueError:
            return ToolResult.failure("start must be YYYY-MM-DD")
        tz = datetime.now().astimezone().tzinfo
        start = datetime(first.year, first.month, first.day, tzinfo=tz)
        events = calendar.events_between(start, start + timedelta(days=inp.days))
        if not events:
            return ToolResult.success("No events in that range.", count=0)
        lines = [f"{e.start:%Y-%m-%d} {e.label()}" + (f" [id {e.id}]" if e.id else "") for e in events[:60]]
        return ToolResult.success(wrap_untrusted("\n".join(lines), "calendar"), count=len(events))

    registry.register(Tool(
        name="get_calendar",
        description="List the user's calendar events (meetings, appointments) for a day or range of days.",
        input_model=CalendarInput, handler=_calendar, risk=RiskLevel.READ_ONLY, log_arguments=True,
        timeout_seconds=30,
    ))
    if not writable:
        return

    def _create(inp: CreateEventInput, ctx: ToolContext) -> ToolResult:
        try:
            start, all_day = _local(inp.start)
            end = _local(inp.end)[0] if inp.end else start + timedelta(minutes=inp.duration_minutes)
        except ValueError:
            return ToolResult.failure("dates must be 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD'")
        if end <= start and not all_day:
            return ToolResult.failure("end must be after start")
        event = calendar.create_event(inp.title, start, end, all_day=all_day, location=inp.location,
                                      description=inp.description)
        return ToolResult.success(f"Created: {event.title} on {start:%Y-%m-%d} "
                                  f"{'(all day)' if all_day else f'{start:%H:%M}–{end:%H:%M}'} [id {event.id}]")

    def _move(inp: MoveEventInput, ctx: ToolContext) -> ToolResult:
        try:
            start, _ = _local(inp.start)
        except ValueError:
            return ToolResult.failure("start must be 'YYYY-MM-DD HH:MM'")
        calendar.update_event(inp.id, start=start, end=start + timedelta(minutes=inp.duration_minutes))
        return ToolResult.success(f"Moved to {start:%Y-%m-%d %H:%M}.")

    def _delete(inp: DeleteEventInput, ctx: ToolContext) -> ToolResult:
        calendar.delete_event(inp.id)
        return ToolResult.success(f"Deleted: {inp.title}")

    registry.register(Tool(
        name="create_calendar_event",
        description="Create an event in the user's Google Calendar (the user confirms first).",
        input_model=CreateEventInput, handler=_create, risk=RiskLevel.REVERSIBLE, timeout_seconds=30,
        summarize=lambda i: f"crear evento «{i.title}» el {i.start}"
                            + (f" hasta {i.end}" if i.end else f" ({i.duration_minutes} min)")
                            + (f" en {i.location}" if i.location else ""),
    ))
    registry.register(Tool(
        name="move_calendar_event",
        description="Move an existing Google Calendar event to a new time (the user confirms first).",
        input_model=MoveEventInput, handler=_move, risk=RiskLevel.REVERSIBLE, timeout_seconds=30,
        summarize=lambda i: f"mover el evento {i.id} a {i.start} ({i.duration_minutes} min)",
    ))
    registry.register(Tool(
        name="delete_calendar_event",
        description="Delete an event from the user's Google Calendar (always asks for confirmation).",
        input_model=DeleteEventInput, handler=_delete, risk=RiskLevel.DESTRUCTIVE, timeout_seconds=30,
        summarize=lambda i: f"BORRAR el evento «{i.title}»",
    ))
