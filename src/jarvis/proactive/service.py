"""Background services started by the desktop app: the proactive engine and the Telegram bridge.

The engine wakes every 30 s and decides — through NotificationPolicy — whether something deserves the
user's attention: morning briefing, evening review, overdue tasks, tasks still open in the afternoon,
and calendar events about to start.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jarvis.proactive.briefing import daily_briefing, daily_review, open_task_keys
from jarvis.proactive.policy import NotificationPolicy

if TYPE_CHECKING:
    from jarvis.ui.controller import JarvisApp

logger = logging.getLogger("jarvis.proactive")


def _at(spec: str | None) -> time | None:
    return time.fromisoformat(spec) if spec else None


class ProactiveEngine:
    def __init__(self, app: JarvisApp, now: Any = None) -> None:
        self.app = app
        cfg = app.config.get("proactive", {}) or {}
        self.cfg = cfg
        self.policy = NotificationPolicy(
            app.config.data_dir / "proactive.json",
            minimum_priority=str(cfg.get("minimum_priority", "medium")),
            quiet_hours=cfg.get("quiet_hours"),
            cooldown_minutes=int(cfg.get("cooldown_minutes", 120)),
        )
        self.briefing_at = _at(cfg.get("briefing_time"))
        self.review_at = _at(cfg.get("review_time"))
        self.afternoon_at = _at(cfg.get("afternoon_check"))
        self.event_minutes = int(cfg.get("event_reminder_minutes", 15))
        self._now = now or (lambda: datetime.now().astimezone())
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="jarvis-proactive", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._stop.wait(20)  # let the app settle (Whisper warm-up, index update)
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                logger.exception("proactive tick failed")
            self._stop.wait(30)

    # --- one evaluation -----------------------------------------------------------------------

    def tick(self) -> list[str]:
        """Run every due job once. Returns the keys of what was sent (for tests/debug)."""
        now = self._now()
        sent: list[str] = []
        self.app.rt.index.update()
        if self.briefing_at and now.time() >= self.briefing_at and not self.policy.ran_today("briefing", now):
            self.policy.mark_ran("briefing", now)
            self.policy.state.setdefault("morning_open", {})[now.date().isoformat()] = open_task_keys(self.app)
            if now.time() < (datetime.combine(now.date(), self.briefing_at) + timedelta(hours=4)).time():
                sent.append(self.run_briefing(now))
        if self.review_at and now.time() >= self.review_at and not self.policy.ran_today("review", now):
            self.policy.mark_ran("review", now)
            sent.append(self.run_review(now))
        sent += self._overdue(now)
        if self.afternoon_at and now.time() >= self.afternoon_at:
            sent += self._still_open_today(now)
        sent += self._events(now)
        return [s for s in sent if s]

    def _send(self, key: str, title: str, body: str, priority: str, now: datetime,
              cooldown: timedelta | None = None, speak: bool = False) -> str:
        if not self.policy.allow(key, priority, now, cooldown):
            return ""
        self.policy.record(key, now)
        self.app.notify(title, body, priority, speak=speak)
        return key

    def run_briefing(self, now: datetime | None = None) -> str:
        now = now or self._now()
        text = daily_briefing(self.app, now.date())
        if self.cfg.get("save_briefings", True):
            self._save_note("briefings", now.date(), f"# Briefing {now.date():%Y-%m-%d}\n\n{text}\n")
        return self._send(f"briefing:{now.date()}", "Briefing del día", text, "medium", now,
                          cooldown=timedelta(hours=20), speak=bool(self.cfg.get("speak_briefing", True)))

    def run_review(self, now: datetime | None = None) -> str:
        now = now or self._now()
        morning = (self.policy.state.get("morning_open") or {}).get(now.date().isoformat())
        summary, note = daily_review(self.app, morning, now.date())
        path = self._save_note("reviews", now.date(), note)
        body = f"{summary} ({path})" if path else summary
        return self._send(f"review:{now.date()}", "Repaso del día", body, "medium", now,
                          cooldown=timedelta(hours=20))

    def _save_note(self, folder: str, day: date, content: str) -> str | None:
        """Write into JARVIS/<folder>/YYYY-MM-DD.md. Never overwrites a note the user edited."""
        mem = self.app.rt.memory
        path: Path = mem.root / folder / f"{day:%Y-%m-%d}.md"
        if path.exists():
            return path.relative_to(mem.vault_root).as_posix()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        self.app.rt.index.update_file(path)
        return path.relative_to(mem.vault_root).as_posix()

    def _overdue(self, now: datetime) -> list[str]:
        rows = self.app.rt.index.open_tasks(until=now.date() - timedelta(days=1), include_undated=False, limit=10)
        if not rows:
            return []
        digest = hashlib.sha1("|".join(r["text"] for r in rows).encode(), usedforsecurity=False).hexdigest()[:10]
        lines = "\n".join(f"• {r['text'].split('📅')[0].strip()} (venció {r['due']})" for r in rows[:5])
        title = f"Tienes {len(rows)} tarea{'s' if len(rows) > 1 else ''} atrasada{'s' if len(rows) > 1 else ''}"
        return [self._send(f"overdue:{now.date()}:{digest}", title, lines, "medium", now,
                           cooldown=timedelta(hours=8))]

    def _still_open_today(self, now: datetime) -> list[str]:
        rows = [r for r in self.app.rt.index.open_tasks(until=now.date(), include_undated=False, limit=10)
                if r["due"] == now.date().isoformat()]
        if not rows:
            return []
        lines = "\n".join(f"• {r['text'].split('📅')[0].strip()}" for r in rows[:5])
        return [self._send(f"today-open:{now.date()}", "Aún pendiente para hoy", lines, "medium", now,
                           cooldown=timedelta(hours=20))]

    def _events(self, now: datetime) -> list[str]:
        calendar = getattr(self.app.rt, "calendar", None)
        if calendar is None or not calendar.configured:
            return []
        try:
            upcoming = calendar.events_between(now, now + timedelta(minutes=self.event_minutes))
        except Exception as exc:
            logger.info("calendar check failed", extra={"fields": {"error": type(exc).__name__}})
            return []
        sent = []
        for event in upcoming:
            if event.all_day or event.start < now:
                continue
            minutes = max(1, round((event.start - now).total_seconds() / 60))
            sent.append(self._send(
                f"event:{event.start.isoformat()}:{event.title}", f"En {minutes} min: {event.title}",
                event.label(), "high", now, cooldown=timedelta(hours=12), speak=True))
        return sent


def start_services(app: JarvisApp) -> list[Any]:
    services: list[Any] = []
    if app.config.get("proactive.enabled", True):
        engine = ProactiveEngine(app)
        engine.start()
        services.append(engine)
        app.proactive = engine
    token = app.config.secrets.get("TELEGRAM_BOT_TOKEN")
    chat_id = app.config.get("telegram.chat_id")
    if token and chat_id and app.config.get("telegram.enabled", True):
        from jarvis.integrations.telegram import TelegramClient, TelegramService

        tg = TelegramService(
            app, TelegramClient(token), int(chat_id),
            min_priority=str(app.config.get("telegram.min_priority", "high")),
            voice_replies=bool(app.config.get("telegram.voice_replies", False)),
        )
        tg.start()
        services.append(tg)
    return services
