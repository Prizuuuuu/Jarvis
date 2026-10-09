"""Apps Script calendar bridge: protocol, redirects, secrets handling — offline."""

import json
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from jarvis.config import load_config, set_env_value
from jarvis.errors import ProviderError, ProviderNotConfigured
from jarvis.integrations.calendar_script import PLACEHOLDER, AppsScriptCalendar, new_secret, script_source
from jarvis.integrations.http import request_json

TZ = ZoneInfo("America/Caracas")
SECRET = "s" * 48
URL = "https://script.google.com/macros/s/abc/exec"


class FakeScript:
    """Behaves like the deployed doPost: checks the secret and answers per action."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def __call__(self, req: Any, timeout: float) -> Any:
        import io

        body = json.loads(req.data)
        self.requests.append(body)
        if body.get("secret") != SECRET:
            payload: dict[str, Any] = {"ok": False, "error": "unauthorized"}
        elif body["action"] == "ping":
            payload = {"ok": True, "calendar": "Lucas", "timeZone": "America/Caracas"}
        elif body["action"] == "list":
            payload = {"ok": True, "events": [
                {"id": "a@google.com", "title": "Reunión", "allDay": False,
                 "start": "2026-10-05T19:00:00.000Z", "end": "2026-10-05T20:00:00.000Z", "location": "Meet"},
                {"id": "b@google.com", "title": "Cumple", "allDay": True, "start": "2026-10-05", "end": "2026-10-06"},
            ]}
        elif body["action"] == "create":
            payload = {"ok": True, "event": {"id": "new@google.com", "title": body["title"],
                                             "allDay": bool(body.get("allDay")),
                                             "start": body.get("start") or body.get("date"),
                                             "end": body.get("end") or body.get("date")}}
        elif body["action"] == "delete":
            payload = {"ok": False, "error": "event not found"}
        else:
            payload = {"ok": True, "event": {}}

        class Resp(io.BytesIO):
            def __enter__(self) -> "Resp":
                return self

            def __exit__(self, *a: Any) -> None: ...

        return Resp(json.dumps(payload).encode())


def test_list_parses_timed_and_all_day_events() -> None:
    cal = AppsScriptCalendar(URL, SECRET, opener=FakeScript())
    events = cal.events_on(date(2026, 10, 5))
    assert [(e.title, e.all_day) for e in events] == [("Cumple", True), ("Reunión", False)]
    meeting = events[1]
    assert meeting.start.astimezone(TZ).hour == 15 and meeting.id == "a@google.com"
    assert events[0].start.date() == date(2026, 10, 5)


def test_create_sends_local_times_and_all_day_date() -> None:
    fake = FakeScript()
    cal = AppsScriptCalendar(URL, SECRET, opener=fake)
    start = datetime(2026, 10, 6, 9, 0, tzinfo=TZ)
    event = cal.create_event("Dentista", start, start + timedelta(hours=1), location="Centro")
    sent = fake.requests[-1]
    assert sent["action"] == "create" and sent["start"] == "2026-10-06T09:00:00-04:00" and event.id == "new@google.com"
    cal.create_event("Viaje", start, start, all_day=True)
    assert fake.requests[-1]["allDay"] is True and fake.requests[-1]["date"] == "2026-10-06"


def test_errors_are_typed() -> None:
    cal = AppsScriptCalendar(URL, "wrong" * 10, opener=FakeScript())
    with pytest.raises(ProviderNotConfigured):
        cal.ping()
    with pytest.raises(ProviderError, match="event not found"):
        AppsScriptCalendar(URL, SECRET, opener=FakeScript()).delete_event("zzz")


def test_only_script_google_urls_and_long_secrets_count_as_configured() -> None:
    assert AppsScriptCalendar(URL, SECRET).configured
    assert not AppsScriptCalendar("https://evil.example/exec", SECRET).configured
    assert not AppsScriptCalendar(URL, "short").configured
    with pytest.raises(ProviderNotConfigured):
        AppsScriptCalendar(None, None).events_on(date.today())


def test_post_follows_apps_script_302_redirect_as_get() -> None:
    """Apps Script answers POST /exec with 302 → googleusercontent echo URL that must be fetched with GET."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None: ...

        def do_POST(self) -> None:
            seen.append("POST " + self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302)
            self.send_header("Location", "/echo?user_content_key=x")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            seen.append("GET " + self.path)
            body = b'{"ok": true, "calendar": "x"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        data = request_json("POST", f"http://127.0.0.1:{server.server_address[1]}/exec", service="t",
                            body={"secret": "x", "action": "ping"})
    finally:
        server.shutdown()
    assert data == {"ok": True, "calendar": "x"}
    assert seen == ["POST /exec", "GET /echo?user_content_key=x"]


def test_script_source_embeds_secret_and_env_update(tmp_path: Path) -> None:
    secret = new_secret()
    code = script_source(secret)
    assert PLACEHOLDER not in code and f'const SECRET = "{secret}";' in code and len(secret) >= 40
    assert "function doPost" in code and "safeEqual" in code
    env = tmp_path / ".env"
    env.write_text("FISH_API_KEY=abc\n# comentario\nGCAL_SCRIPT_SECRET=old\n", encoding="utf-8")
    set_env_value(env, "GCAL_SCRIPT_SECRET", secret)
    set_env_value(env, "GCAL_SCRIPT_URL", URL)
    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines == ["FISH_API_KEY=abc", "# comentario", f"GCAL_SCRIPT_SECRET={secret}", f"GCAL_SCRIPT_URL={URL}"]


def test_runtime_prefers_script_calendar_and_registers_write_tools(vault: Path) -> None:
    from jarvis.app import build_runtime
    from jarvis.providers.llm.scripted import ScriptedProvider

    cfg = load_config(root=vault, environ={"GCAL_SCRIPT_URL": URL, "GCAL_SCRIPT_SECRET": SECRET})
    rt = build_runtime(cfg, llm=ScriptedProvider([]), update_index=False)
    assert type(rt.calendar).__name__ == "AppsScriptCalendar"
    names = {t.name for t in rt.registry.all()}
    assert {"get_calendar", "create_calendar_event", "move_calendar_event", "delete_calendar_event"} <= names
    assert SECRET not in repr(cfg.secrets) and URL not in json.dumps(cfg.raw)
    rt.close()
