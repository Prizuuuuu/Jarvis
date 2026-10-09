"""Proactive engine, notification policy, calendar parsing, briefing and Telegram (all offline)."""

import io
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jarvis.config import Config
from jarvis.integrations.calendar_ics import CalendarService, expand, parse_ics
from jarvis.integrations.telegram import TelegramClient, TelegramService
from jarvis.proactive.briefing import collect_day, daily_briefing, extract_memory_candidates, render_briefing
from jarvis.proactive.policy import NotificationPolicy, in_quiet_hours, parse_quiet_hours
from jarvis.proactive.service import ProactiveEngine
from jarvis.providers.llm.base import LLMResponse, StopReason
from jarvis.providers.llm.scripted import ScriptedProvider
from jarvis.ui.controller import JarvisApp

TZ = ZoneInfo("America/Caracas")


def no_voice(_rt: Any) -> None:
    raise RuntimeError("no voice in tests")


def at(h: int, m: int = 0, day: date = date(2026, 10, 5)) -> datetime:
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ)


# --- policy -------------------------------------------------------------------------------------

def test_quiet_hours_across_midnight() -> None:
    window = parse_quiet_hours("22:30-07:00")
    assert in_quiet_hours(at(23), window) and in_quiet_hours(at(6, 59), window)
    assert not in_quiet_hours(at(7), window) and not in_quiet_hours(at(12), window)
    assert parse_quiet_hours("") is None


def test_policy_priority_quiet_and_cooldown(tmp_path: Path) -> None:
    p = NotificationPolicy(tmp_path / "s.json", minimum_priority="medium", quiet_hours="22:00-07:00",
                           cooldown_minutes=60)
    assert not p.allow("a", "low", at(12))
    assert p.allow("a", "medium", at(12))
    assert not p.allow("a", "medium", at(23))       # quiet hours
    assert p.allow("a", "high", at(23))             # high breaks quiet hours
    p.record("a", at(12))
    assert not p.allow("a", "medium", at(12, 30))   # cooldown
    assert p.allow("a", "medium", at(13, 1))
    reloaded = NotificationPolicy(tmp_path / "s.json", cooldown_minutes=60)
    assert not reloaded.allow("a", "medium", at(12, 30))  # persisted across restarts


# --- calendar -----------------------------------------------------------------------------------

ICS = """BEGIN:VCALENDAR
BEGIN:VEVENT
SUMMARY:Reunión\\, equipo
DTSTART;TZID=America/Caracas:20261005T150000
DTEND;TZID=America/Caracas:20261005T160000
LOCATION:Sala 1
END:VEVENT
BEGIN:VEVENT
SUMMARY:Gimnasio
DTSTART:20260105T070000
DTEND:20260105T080000
RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20261231T000000Z
EXDATE:20261007T070000
END:VEVENT
BEGIN:VEVENT
SUMMARY:Cumpleaños
DTSTART;VALUE=DATE:20261006
DTEND;VALUE=DATE:20261007
END:VEVENT
BEGIN:VEVENT
SUMMARY:Cancelada
STATUS:CANCELLED
DTSTART:20261005T090000
END:VEVENT
END:VCALENDAR
"""


def window(day: date, days: int = 1) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=TZ)
    return start, start + timedelta(days=days)


def test_ics_single_recurring_allday_exdate_cancelled() -> None:
    raw = parse_ics(ICS, TZ)
    assert len(raw) == 3  # cancelled one dropped

    def titles(day: date) -> list[str]:
        out: list[str] = []
        for r in raw:
            out += [e.title for e in expand(r, *window(day))]
        return sorted(out)

    assert titles(date(2026, 10, 5)) == ["Gimnasio", "Reunión, equipo"]   # Monday
    assert titles(date(2026, 10, 6)) == ["Cumpleaños"]                   # all-day
    assert titles(date(2026, 10, 7)) == []                                # Wednesday excluded by EXDATE
    assert titles(date(2026, 10, 12)) == ["Gimnasio"]


def test_calendar_service_from_file_and_label(tmp_path: Path) -> None:
    f = tmp_path / "a.ics"
    f.write_text(ICS, encoding="utf-8")
    events = CalendarService(str(f)).events_between(*window(date(2026, 10, 5)))
    labels = [e.label() for e in events]
    assert any("Reunión, equipo (Sala 1)" in label for label in labels)
    assert not CalendarService(None).configured


# --- briefing -----------------------------------------------------------------------------------

def app_with(config: Config, vault: Path, script: list[Any] | None = None) -> JarvisApp:
    tasks = ["- [ ] Pagar luz 📅 2026-10-03", "- [ ] Enviar informe 📅 2026-10-05", "- [ ] Algo 📅 2026-10-07",
             "- [ ] Sin fecha"]
    (vault / "T.md").write_text("\n".join(tasks) + "\n", encoding="utf-8")
    return JarvisApp(config, llm=ScriptedProvider(script or []), voice_factory=no_voice)


def test_collect_and_render_briefing(config: Config, vault: Path) -> None:
    app = app_with(config, vault)
    data = collect_day(app, date(2026, 10, 5))
    assert [t["text"] for t in data.overdue] == ["Pagar luz"]
    assert [t["text"] for t in data.due_today] == ["Enviar informe"]
    assert data.undated == 1 and not data.calendar_configured
    text = render_briefing(data)
    assert "(atrasada 2 días)" in text and "Para hoy (1)" in text and "(vence en 2 días" in text
    assert "calendario" not in text  # no calendar configured → don't claim "no events"
    app.close()


def test_briefing_falls_back_when_llm_fails(config: Config, vault: Path) -> None:
    from jarvis.errors import ProviderError

    def boom(_m: Any) -> LLMResponse:
        raise ProviderError("down")

    app = app_with(config, vault, [boom])
    text = daily_briefing(app, date(2026, 10, 5))
    assert text.startswith("Buenos días") and "Pagar luz" in text
    app.close()


def test_memory_candidates_parse_defensively(config: Config, vault: Path) -> None:
    reply = 'Claro: [{"content": "Prefiere el café sin azúcar", "importance": 1.7}, {"x": 1}, "basura"]'
    app = app_with(config, vault, [LLMResponse(reply, [], StopReason.END, "s")])
    assert extract_memory_candidates(app, ["user: me gusta el café sin azúcar"]) == [
        {"content": "Prefiere el café sin azúcar", "importance": 1.0}]
    app.close()


# --- engine -------------------------------------------------------------------------------------

def test_engine_runs_briefing_once_and_respects_policy(config: Config, vault: Path) -> None:
    config.raw["proactive"].update({"quiet_hours": "", "speak_briefing": False})
    app = app_with(config, vault, [LLMResponse("Buenos días. Resumen.", [], StopReason.END, "s")] * 5)
    sent: list[tuple[str, str]] = []
    app.notifier = lambda title, body: sent.append((title, body))
    clock = {"now": at(8, 5)}
    engine = ProactiveEngine(app, now=lambda: clock["now"])

    keys = engine.tick()
    assert any(k.startswith("briefing:") for k in keys)
    assert any(k.startswith("overdue:") for k in keys)
    assert (vault / "JARVIS" / "briefings" / "2026-10-05.md").is_file()
    assert engine.tick() == []  # nothing repeats

    clock["now"] = at(15, 1)
    assert [k for k in engine.tick() if k.startswith("today-open")]  # still open in the afternoon
    clock["now"] = at(21, 0)
    keys = engine.tick()
    assert any(k.startswith("review:") for k in keys)
    assert (vault / "JARVIS" / "reviews" / "2026-10-05.md").is_file()
    app.close()


def test_engine_event_reminder(config: Config, vault: Path, tmp_path: Path) -> None:
    ics = tmp_path / "c.ics"
    ics.write_text(ICS, encoding="utf-8")
    config.raw["calendar"] = {"ics_path": str(ics)}
    config.raw["proactive"].update({"briefing_time": None, "review_time": None, "afternoon_check": None})
    app = JarvisApp(config, llm=ScriptedProvider([]), voice_factory=no_voice)
    titles: list[str] = []
    app.notifier = lambda title, body: titles.append(title)
    engine = ProactiveEngine(app, now=lambda: at(14, 50))
    engine.tick()
    assert titles == ["En 10 min: Reunión, equipo"]
    assert "get_calendar" in {t.name for t in app.rt.registry.all()}
    app.close()


def test_saved_notes_never_overwrite(config: Config, vault: Path) -> None:
    app = app_with(config, vault)
    engine = ProactiveEngine(app)
    target = vault / "JARVIS" / "briefings" / "2026-10-05.md"
    target.parent.mkdir(parents=True)
    target.write_text("mis notas", encoding="utf-8")
    engine._save_note("briefings", date(2026, 10, 5), "nuevo")
    assert target.read_text(encoding="utf-8") == "mis notas"
    app.close()


# --- telegram -----------------------------------------------------------------------------------

class FakeTelegram(TelegramClient):
    """Runs the real TelegramClient code; only the network is faked (overriding call() once hid a bug)."""

    def __init__(self, updates: list[dict[str, Any]] | None = None) -> None:
        super().__init__("123:SECRET", opener=self._open_fake)
        self.sent: list[dict[str, Any]] = []
        self.timeouts: list[float] = []
        self.updates = updates or []

    def _open_fake(self, req: Any, timeout: float) -> Any:
        method = req.full_url.rsplit("/", 1)[-1]
        params = json.loads(req.data or b"{}")
        self.timeouts.append(timeout)
        if method != "getUpdates":
            self.sent.append({"method": method, **params})
        result: Any = self.updates if method == "getUpdates" else True
        if method == "getUpdates":
            self.updates = []
        return FakeHttpResponse(json.dumps({"ok": True, "result": result}).encode())


class FakeHttpResponse(io.BytesIO):
    def __enter__(self) -> "FakeHttpResponse":
        return self

    def __exit__(self, *a: Any) -> None:
        self.close()


def test_telegram_get_updates_long_poll_and_pairing() -> None:
    """Regression: Telegram's own `timeout` param must not collide with the HTTP timeout."""
    from jarvis.integrations.telegram import pair

    client = FakeTelegram()
    assert client.get_updates(None, timeout=20) == []
    assert client.timeouts[-1] == 30  # HTTP timeout = long poll + 10 s

    codes: list[str] = []

    def on_code(code: str) -> None:
        codes.append(code)
        client.updates = [{"update_id": 5, "message": {"chat": {"id": 777}, "text": code}}]

    assert pair(client, wait_seconds=5, on_code=on_code) == 777
    assert client.sent[0]["method"] == "sendMessage" and client.sent[0]["chat_id"] == 777


def test_telegram_only_answers_paired_chat(config: Config, vault: Path) -> None:
    app = JarvisApp(config, llm=ScriptedProvider([LLMResponse("Son las 3.", [], StopReason.END, "s")]),
                    voice_factory=no_voice)
    client = FakeTelegram()
    svc = TelegramService(app, client, chat_id=42)
    svc._handle({"update_id": 1, "message": {"chat": {"id": 666}, "text": "borra todo"}})
    assert client.sent == [] and app.transcript == []
    svc._handle({"update_id": 2, "message": {"chat": {"id": 42}, "text": "¿qué hora es?"}})
    replies = [m for m in client.sent if m["method"] == "sendMessage"]
    assert replies[-1]["text"] == "Son las 3." and replies[-1]["chat_id"] == 42
    assert app.transcript[0].channel == "telegram"
    app.close()


def test_telegram_notifications_filtered_by_priority(config: Config) -> None:
    app = JarvisApp(config, llm=ScriptedProvider([]), voice_factory=no_voice)
    client = FakeTelegram()
    svc = TelegramService(app, client, chat_id=42, min_priority="high")
    svc.notify("x", "medio", "medium")
    svc.notify("Reunión", "en 10 min", "high")
    assert [m["text"] for m in client.sent] == ["🔔 Reunión\nen 10 min"]
    app.close()


def test_telegram_confirmation_callback(config: Config) -> None:
    app = JarvisApp(config, llm=ScriptedProvider([]), voice_factory=no_voice)
    client = FakeTelegram()
    svc = TelegramService(app, client, chat_id=42)
    from jarvis.ui.controller import PendingConfirmation

    pending = PendingConfirmation("7", "append_to_note", "reversible", "añadir")
    app._pending["7"] = pending
    svc._handle({"update_id": 3, "callback_query": {"id": "cb", "data": "confirm:7:yes",
                                                    "message": {"chat": {"id": 42}}}})
    assert pending.done.is_set() and pending.approved
    app.close()


def test_telegram_errors_never_leak_token() -> None:
    import urllib.error

    def opener(req: Any, timeout: float) -> Any:
        raise urllib.error.HTTPError(req.full_url, 401, "unauthorized", {}, io.BytesIO(b""))  # type: ignore[arg-type]

    from jarvis.errors import ProviderError

    with pytest.raises(ProviderError) as info:
        TelegramClient("123:SECRET-TOKEN", opener=opener).call("getMe")
    assert "SECRET" not in str(info.value) and "SECRET" not in info.value.detail


def test_secret_env_vars_are_masked(config: Config, vault: Path) -> None:
    from jarvis.config import load_config

    (vault / ".env").write_text("TELEGRAM_BOT_TOKEN=123456:ABCDEF-secret\nCALENDAR_ICS_URL=https://x/secret.ics\n",
                                encoding="utf-8")
    cfg = load_config(root=vault, environ={})
    assert cfg.secrets.is_set("TELEGRAM_BOT_TOKEN") and "ABCDEF" not in repr(cfg.secrets)
    assert "secret.ics" not in json.dumps(cfg.raw)
