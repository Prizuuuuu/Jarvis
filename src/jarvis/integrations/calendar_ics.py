"""Read-only calendar from an iCalendar (.ics) feed or file.

Google Calendar, Outlook and iCloud all expose a private "secret address in iCal format": paste it in
.env as CALENDAR_ICS_URL (it is a secret: anyone with it can read the calendar). A local .ics file
path also works. Supports single events, all-day events and the common recurrence rules
(DAILY / WEEKLY with BYDAY, with INTERVAL, COUNT, UNTIL, EXDATE).
"""

from __future__ import annotations

import logging
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger("jarvis.calendar")

WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
MAX_OCCURRENCES = 2000


@dataclass(frozen=True)
class CalendarEvent:
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str = ""
    id: str = ""  # provider id (Google Calendar); empty for read-only iCal feeds

    def label(self) -> str:
        when = "todo el día" if self.all_day else f"{self.start:%H:%M}–{self.end:%H:%M}"
        where = f" ({self.location})" if self.location else ""
        return f"{when}: {self.title}{where}"


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw.startswith((" ", "\t")) and lines:
            lines[-1] += raw[1:]
        elif raw:
            lines.append(raw)
    return lines


def _unescape(value: str) -> str:
    return value.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\").strip()


def _parse_dt(value: str, params: dict[str, str], local: tzinfo) -> tuple[datetime, bool]:
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        d = datetime.strptime(value[:8], "%Y%m%d")
        return d.replace(tzinfo=local), True
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).astimezone(local), False
    tz = local
    if "TZID" in params:
        try:
            tz = ZoneInfo(params["TZID"])
        except (ZoneInfoNotFoundError, ValueError):
            tz = local
    return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=tz).astimezone(local), False


def parse_ics(text: str, local: tzinfo | None = None) -> list[dict[str, object]]:
    """Raw VEVENTs as dicts (start, end, all_day, title, location, rrule, exdates)."""
    local = local or datetime.now().astimezone().tzinfo or UTC
    events: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            current = {"exdates": []}
            continue
        if line == "END:VEVENT":
            if current is not None and "start" in current:
                current.setdefault("end", current["start"])
                events.append(current)
            current = None
            continue
        if current is None or ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, *raw_params = head.split(";")
        params = dict(p.split("=", 1) for p in raw_params if "=" in p)
        if name == "SUMMARY":
            current["title"] = _unescape(value)
        elif name == "LOCATION":
            current["location"] = _unescape(value)
        elif name in ("DTSTART", "DTEND"):
            dt, all_day = _parse_dt(value, params, local)
            current["start" if name == "DTSTART" else "end"] = dt
            if name == "DTSTART":
                current["all_day"] = all_day
        elif name == "RRULE":
            current["rrule"] = dict(p.split("=", 1) for p in value.split(";") if "=" in p)
        elif name == "EXDATE":
            exdates = current["exdates"]
            assert isinstance(exdates, list)
            for v in value.split(","):
                exdates.append(_parse_dt(v, params, local)[0])
        elif name == "STATUS" and value.strip().upper() == "CANCELLED":
            current["cancelled"] = True
    return [e for e in events if not e.get("cancelled")]


def expand(raw: dict[str, object], start: datetime, end: datetime) -> list[CalendarEvent]:
    """Occurrences of one event inside [start, end)."""
    first = raw["start"]
    last = raw["end"]
    assert isinstance(first, datetime) and isinstance(last, datetime)
    duration = last - first
    all_day = bool(raw.get("all_day"))
    title = str(raw.get("title") or "(sin título)")
    location = str(raw.get("location") or "")
    raw_exdates = raw.get("exdates")
    exdates = {d.replace(second=0, microsecond=0) for d in (raw_exdates if isinstance(raw_exdates, list) else [])
               if isinstance(d, datetime)}

    def make(s: datetime) -> CalendarEvent:
        return CalendarEvent(title, s, s + duration, all_day, location)

    rule = raw.get("rrule")
    if not isinstance(rule, dict):
        return [make(first)] if first < end and first + duration > start else []

    freq = rule.get("FREQ", "")
    if freq not in ("DAILY", "WEEKLY"):
        # Unsupported recurrence (MONTHLY/YEARLY…): show the first occurrence only, never guess.
        return [make(first)] if start <= first < end else []
    interval = int(rule.get("INTERVAL", "1") or 1)
    count = int(rule["COUNT"]) if "COUNT" in rule else None
    until = _parse_dt(rule["UNTIL"], {}, first.tzinfo or UTC)[0] if "UNTIL" in rule else None
    byday = [WEEKDAYS[d[-2:]] for d in rule.get("BYDAY", "").split(",") if d[-2:] in WEEKDAYS] or [first.weekday()]

    out: list[CalendarEvent] = []
    produced = 0
    day = first
    for _ in range(MAX_OCCURRENCES * 7):
        if (until and day > until) or (count is not None and produced >= count) or day >= end:
            break
        if freq == "DAILY":
            ok = (day.date() - first.date()).days % interval == 0
        else:
            weeks = ((day.date() - first.date()).days - day.weekday() + first.weekday()) // 7
            ok = day.weekday() in byday and weeks % interval == 0
        if ok and day >= first:
            produced += 1
            if day.replace(second=0, microsecond=0) not in exdates and day + duration > start:
                out.append(make(day))
        day = day + timedelta(days=1)
    return out


class CalendarService:
    def __init__(self, source: str | None, ttl_seconds: int = 600) -> None:
        self.source = (source or "").strip()
        self.ttl = ttl_seconds
        self._cache: tuple[float, list[dict[str, object]]] | None = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.source)

    def _load(self) -> list[dict[str, object]]:
        with self._lock:
            if self._cache and time.time() - self._cache[0] < self.ttl:
                return self._cache[1]
            if self.source.startswith(("http://", "https://", "webcal://")):
                url = "https://" + self.source.split("://", 1)[1] if self.source.startswith("webcal") else self.source
                req = urllib.request.Request(url, headers={"User-Agent": "JARVIS-local/0.1"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    text = resp.read().decode("utf-8", errors="replace")
            else:
                text = Path(self.source).expanduser().read_text(encoding="utf-8", errors="replace")
            events = parse_ics(text)
            self._cache = (time.time(), events)
            return events

    def events_between(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        if not self.configured:
            return []
        out: list[CalendarEvent] = []
        for raw in self._load():
            out.extend(expand(raw, start, end))
        return sorted(out, key=lambda e: e.start)

    def events_on(self, day: date) -> list[CalendarEvent]:
        tz = datetime.now().astimezone().tzinfo
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        return self.events_between(start, start + timedelta(days=1))
