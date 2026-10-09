"""Proactivity ≠ spam: priority threshold, quiet hours and per-topic cooldowns."""

from __future__ import annotations

import contextlib
import json
import threading
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

PRIORITIES = {"low": 0, "medium": 1, "high": 2}


def parse_quiet_hours(spec: str | None) -> tuple[time, time] | None:
    """'22:30-07:00' → (22:30, 07:00). Empty → no quiet hours."""
    if not spec:
        return None
    start, _, end = spec.partition("-")
    return time.fromisoformat(start.strip()), time.fromisoformat(end.strip())


def in_quiet_hours(now: datetime, window: tuple[time, time] | None) -> bool:
    if window is None:
        return False
    start, end = window
    t = now.time()
    return start <= t < end if start < end else (t >= start or t < end)


class NotificationPolicy:
    """Decides whether a proactive message may be sent now, and remembers what was sent (on disk)."""

    def __init__(
        self,
        state_file: Path,
        *,
        minimum_priority: str = "medium",
        quiet_hours: str | None = None,
        cooldown_minutes: int = 120,
    ) -> None:
        self.state_file = state_file
        self.minimum = PRIORITIES.get(minimum_priority, 1)
        self.quiet = parse_quiet_hours(quiet_hours)
        self.cooldown = timedelta(minutes=cooldown_minutes)
        self._lock = threading.Lock()
        self.state: dict[str, Any] = {"sent": {}, "runs": {}}
        if state_file.is_file():
            with contextlib.suppress(ValueError, OSError):
                self.state.update(json.loads(state_file.read_text(encoding="utf-8")))

    def _save(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.state_file)

    def allow(self, key: str, priority: str, now: datetime, cooldown: timedelta | None = None) -> bool:
        level = PRIORITIES.get(priority, 1)
        if level < self.minimum:
            return False
        # High-priority messages are the only ones allowed to break quiet hours.
        if in_quiet_hours(now, self.quiet) and level < PRIORITIES["high"]:
            return False
        with self._lock:
            last = self.state["sent"].get(key)
            return not (last and now - datetime.fromisoformat(last) < (cooldown or self.cooldown))

    def record(self, key: str, now: datetime) -> None:
        with self._lock:
            self.state["sent"][key] = now.isoformat()
            # Bound the file: forget entries older than a week.
            cutoff = now - timedelta(days=7)
            self.state["sent"] = {k: v for k, v in self.state["sent"].items() if datetime.fromisoformat(v) > cutoff}
            self._save()

    def ran_today(self, job: str, now: datetime) -> bool:
        return bool(self.state["runs"].get(job) == now.date().isoformat())

    def mark_ran(self, job: str, now: datetime) -> None:
        with self._lock:
            self.state["runs"][job] = now.date().isoformat()
            self._save()
