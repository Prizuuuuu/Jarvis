"""Desktop backend: HTTP API security, controller turns, confirmations, export. No browser needed."""

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from jarvis.config import Config
from jarvis.providers.llm.base import LLMResponse, StopReason, ToolCall
from jarvis.providers.llm.scripted import ScriptedProvider
from jarvis.ui.controller import JarvisApp
from jarvis.ui.hotkey import parse_hotkey
from jarvis.ui.server import JarvisServer
from jarvis.ui.wakeword import split_wake


def no_voice(_rt: Any) -> None:
    raise RuntimeError("voice disabled in tests")


@pytest.fixture
def served(config: Config) -> Iterator[tuple[JarvisApp, JarvisServer]]:
    script = [LLMResponse("Hola, soy JARVIS.", [], StopReason.END, "s")] * 5
    app = JarvisApp(config, llm=ScriptedProvider(script), voice_factory=no_voice, confirm_timeout=5)
    server = JarvisServer(app)
    server.start()
    yield app, server
    server.stop()
    app.close()


def call(server: JarvisServer, path: str, body: dict[str, Any] | None = None,
         headers: dict[str, str] | None = None) -> tuple[int, Any]:
    h = {"X-Jarvis-Token": server.token, "Content-Type": "application/json", **(headers or {})}
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", data=data, headers=h,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw[:1] in (b"{", b"[") else raw.decode()
    except urllib.error.HTTPError as exc:
        return exc.code, None


def wait(cond: Any, timeout: float = 5) -> None:
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.02)


# --- security -----------------------------------------------------------------------------------

def test_requires_token(served: tuple[JarvisApp, JarvisServer]) -> None:
    _, server = served
    assert call(server, "/api/state", headers={"X-Jarvis-Token": "wrong"})[0] == 401
    assert call(server, "/api/message", {"text": "hola"}, headers={"X-Jarvis-Token": ""})[0] == 403
    assert call(server, "/api/ping", headers={"X-Jarvis-Token": ""})[0] == 200


def test_rejects_foreign_host_and_origin(served: tuple[JarvisApp, JarvisServer]) -> None:
    _, server = served
    assert call(server, "/api/state", headers={"Host": "evil.example"})[0] == 403
    assert call(server, "/api/clear", {}, headers={"Origin": "http://evil.example"})[0] == 403
    assert call(server, "/api/clear", {}, headers={"Origin": f"http://127.0.0.1:{server.port}"})[0] == 200


def test_static_files_cannot_escape_web_folder(served: tuple[JarvisApp, JarvisServer]) -> None:
    _, server = served
    for path in ("/static/../server.py", "/static/..%2Fserver.py", "/static/.env"):
        assert call(server, path)[0] == 404
    status, body = call(server, "/static/app.js")
    assert status == 200 and "EventSource" in body


def test_only_loopback_binding(config: Config) -> None:
    app = JarvisApp(config, llm=ScriptedProvider([]), voice_factory=no_voice)
    with pytest.raises(ValueError):
        JarvisServer(app, host="0.0.0.0")
    app.close()


def test_snapshot_never_contains_secrets(served: tuple[JarvisApp, JarvisServer]) -> None:
    _, server = served
    status, state = call(server, "/api/state")
    assert status == 200 and "sk-ant-test-secret" not in json.dumps(state)
    assert state["voice_error"] is None or "voice disabled" in state["voice_error"]


# --- turns, events, export ----------------------------------------------------------------------

def test_message_turn_streams_events_and_exports(served: tuple[JarvisApp, JarvisServer]) -> None:
    app, server = served
    q = app.hub.subscribe()
    assert call(server, "/api/message", {"text": "hola", "speak": False}) == (200, {"accepted": True})
    wait(lambda: len(app.transcript) == 2)
    kinds = []
    while not q.empty():
        kinds.append(q.get()["type"])
    assert {"user", "assistant_start", "delta", "assistant"} <= set(kinds)
    assert app.commands == 1 and app.transcript[1].text == "Hola, soy JARVIS."
    status, md = call(server, "/api/export")
    assert status == 200 and "**Tú**" in md and "Hola, soy JARVIS." in md
    call(server, "/api/clear", {})
    assert app.transcript == [] and app.sessions == 2


def test_stats_and_settings(served: tuple[JarvisApp, JarvisServer]) -> None:
    _, server = served
    status, stats = call(server, "/api/stats")
    assert status == 200 and {"cpu", "ram_percent", "uptime_s", "commands"} <= set(stats)
    status, settings = call(server, "/api/settings", {"speak": False, "unknown": 1})
    assert settings == {"speak": False, "muted": False}


def test_confirmation_round_trip_through_ui(config: Config, vault: Path) -> None:
    call_ = ToolCall("c1", "append_to_note", {"path": "Proyectos/X.md", "text": "nueva línea"})
    llm = ScriptedProvider([LLMResponse("", [call_], StopReason.TOOL_USE, "s"),
                            LLMResponse("Listo.", [], StopReason.END, "s")])
    app = JarvisApp(config, llm=llm, voice_factory=no_voice, confirm_timeout=5)
    q = app.hub.subscribe()
    app.send_message("añade una línea", speak=False)
    confirm = None
    for _ in range(200):
        ev = q.get(timeout=5)
        if ev["type"] == "confirm":
            confirm = ev
            break
    assert confirm and confirm["tool"] == "append_to_note"
    assert app.state == "waiting_confirmation"
    assert app.resolve_confirmation(confirm["id"], True)
    wait(lambda: len(app.transcript) == 2)
    assert (vault / "Proyectos" / "X.md").read_text(encoding="utf-8").endswith("nueva línea\n")
    app.close()


def test_confirmation_timeout_denies(config: Config, vault: Path) -> None:
    call_ = ToolCall("c1", "append_to_note", {"path": "Proyectos/X.md", "text": "no"})
    llm = ScriptedProvider([LLMResponse("", [call_], StopReason.TOOL_USE, "s"),
                            LLMResponse("Cancelado.", [], StopReason.END, "s")])
    app = JarvisApp(config, llm=llm, voice_factory=no_voice, confirm_timeout=0.2)
    app.send_message("añade", speak=False)
    wait(lambda: len(app.transcript) == 2)
    assert "no" not in (vault / "Proyectos" / "X.md").read_text(encoding="utf-8").splitlines()[-1]
    app.close()


def test_voice_unavailable_is_reported_not_raised(served: tuple[JarvisApp, JarvisServer]) -> None:
    app, server = served
    q = app.hub.subscribe()
    assert call(server, "/api/voice/start", {}) == (200, {"listening": False})
    assert q.get(timeout=2)["type"] == "error"


def test_provider_error_becomes_friendly_event(config: Config) -> None:
    from jarvis.errors import ProviderError

    def boom(_m: Any) -> LLMResponse:
        raise ProviderError("down")

    app = JarvisApp(config, llm=ScriptedProvider([boom]), voice_factory=no_voice)
    q = app.hub.subscribe()
    app.send_message("hola", speak=False)
    error = None
    for _ in range(20):
        event = q.get(timeout=5)
        if event["type"] == "error":
            error = event
            break
    assert error is not None and "Traceback" not in error["message"] and "down" not in error["message"]
    wait(lambda: app.state == "idle")
    assert app.state == "idle"
    app.close()


def test_hub_drops_events_for_slow_subscribers() -> None:
    from jarvis.ui.controller import EventHub

    hub = EventHub()
    q = hub.subscribe()
    for i in range(600):
        hub.publish("x", i=i)
    assert q.qsize() == 500


def test_concurrent_messages_do_not_corrupt_history(config: Config) -> None:
    llm = ScriptedProvider([LLMResponse("ok", [], StopReason.END, "s")] * 10)
    app = JarvisApp(config, llm=llm, voice_factory=no_voice)
    threads = [threading.Thread(target=app.ask_sync, args=(f"m{i}",)) for i in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    roles = [m.role for m in app.rt.session.messages]
    assert roles == ["user", "assistant"] * 3
    app.close()


# --- hotkey / wake word -------------------------------------------------------------------------

def test_parse_hotkey() -> None:
    assert parse_hotkey("ctrl+shift+space") == (0x0002 | 0x0004, 0x20)
    assert parse_hotkey("alt+F9") == (0x0001, 0x78)
    assert parse_hotkey("win+j") == (0x0008, ord("J"))
    for bad in ("", "ctrl+", "hyper+x", "ctrl+çç"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


@pytest.mark.parametrize(("text", "expected"), [
    ("Jarvis, ¿qué hora es?", (True, "¿qué hora es?")),
    ("oye Jarvis qué tengo hoy", (True, "qué tengo hoy")),
    ("Harvis.", (True, "")),
    ("le dije a jarvis que no", (False, "")),
    ("hola mundo", (False, "")),
])
def test_wake_word(text: str, expected: tuple[bool, str]) -> None:
    assert split_wake(text) == expected
