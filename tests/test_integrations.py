"""Gmail, Google Calendar, Spotify, OAuth, Claude streaming, budget and fallback — all offline."""

import io
import json
import threading
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

import pytest

from jarvis.config import Config, load_config
from jarvis.errors import ProviderError, ProviderNotConfigured
from jarvis.integrations.gmail import GmailService, html_to_text, validate_recipients
from jarvis.integrations.google_calendar import GoogleCalendarService
from jarvis.integrations.oauth import run_loopback_flow
from jarvis.integrations.spotify import SpotifyService
from jarvis.permissions import Decision, PermissionManager
from jarvis.providers.llm.base import LLMResponse, Message, StopReason, Usage
from jarvis.providers.llm.resilient import ResilientProvider, UsageLedger
from jarvis.providers.llm.scripted import ScriptedProvider
from jarvis.security.credentials import MemoryTokenStore
from jarvis.tools.calendar_tools import register_calendar_tools
from jarvis.tools.gmail_tools import register_gmail_tools
from jarvis.tools.registry import ToolRegistry

TZ = ZoneInfo("America/Caracas")


class FakeResp(io.BytesIO):
    def __enter__(self) -> "FakeResp":
        return self

    def __exit__(self, *a: Any) -> None:
        self.close()


class FakeHttp:
    """Routes (method, url-without-query) → JSON payload; records every request."""

    def __init__(self, routes: dict[tuple[str, str], Any]) -> None:
        self.routes = routes
        self.calls: list[dict[str, Any]] = []

    def __call__(self, req: urllib.request.Request, timeout: float) -> FakeResp:
        base = req.full_url.split("?")[0]
        body = req.data.decode() if req.data else ""
        self.calls.append({"method": req.get_method(), "url": req.full_url, "base": base, "body": body,
                           "auth": req.get_header("Authorization")})
        payload = self.routes.get((req.get_method(), base))
        if isinstance(payload, Exception):
            raise payload
        if payload is None:
            raise AssertionError(f"unexpected request {req.get_method()} {base}")
        return FakeResp(json.dumps(payload).encode() if payload != "" else b"")


# --- OAuth loopback -----------------------------------------------------------------------------

def browser_that_consents(code: str = "the-code", tamper_state: bool = False) -> Any:
    def open_browser(url: str) -> None:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        assert q["code_challenge_method"] == ["S256"] and len(q["code_challenge"][0]) >= 43
        state = "forged" if tamper_state else q["state"][0]
        target = f"{q['redirect_uri'][0]}?code={code}&state={state}"
        threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=5).read(), daemon=True).start()

    return open_browser


def test_oauth_loopback_flow_and_state_check() -> None:
    def auth(redirect: str, state: str, challenge: str) -> str:
        return "https://auth.example/?" + urllib.parse.urlencode({
            "redirect_uri": redirect, "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})

    code, redirect, pkce = run_loopback_flow(auth, open_browser=browser_that_consents(), timeout=10)
    assert code == "the-code" and redirect.startswith("http://127.0.0.1:") and len(pkce.verifier) >= 43
    with pytest.raises(ProviderError):
        run_loopback_flow(auth, open_browser=browser_that_consents(tamper_state=True), timeout=10)


# --- Google Calendar ----------------------------------------------------------------------------

GCAL = "https://www.googleapis.com/calendar/v3/calendars/primary"
TOKEN = {"access_token": "AT", "expires_in": 3600}


def test_google_calendar_read_create_delete() -> None:
    http = FakeHttp({
        ("POST", "https://oauth2.googleapis.com/token"): TOKEN,
        ("GET", f"{GCAL}/events"): {"items": [
            {"id": "e1", "summary": "Reunión", "start": {"dateTime": "2026-10-05T15:00:00-04:00"},
             "end": {"dateTime": "2026-10-05T16:00:00-04:00"}, "location": "Meet"},
            {"id": "e2", "summary": "Cumple", "start": {"date": "2026-10-05"}, "end": {"date": "2026-10-06"}},
            {"id": "e3", "status": "cancelled"},
        ]},
        ("POST", f"{GCAL}/events"): {"id": "new1"},
        ("DELETE", f"{GCAL}/events/e1"): "",
    })
    store = MemoryTokenStore()
    store.save("google_calendar", {"refresh_token": "RT"})
    cal = GoogleCalendarService("cid", "csecret", store, opener=http)
    assert cal.configured
    start = datetime(2026, 10, 5, tzinfo=TZ)
    events = cal.events_between(start, start + timedelta(days=1))
    assert [(e.title, e.all_day, e.id) for e in events] == [("Reunión", False, "e1"), ("Cumple", True, "e2")]
    assert events[0].start.hour == 15
    created = cal.create_event("Dentista", datetime(2026, 10, 6, 9, 0, tzinfo=TZ),
                               datetime(2026, 10, 6, 10, 0, tzinfo=TZ), location="Centro")
    body = json.loads(http.calls[-1]["body"])
    assert created.id == "new1" and body["summary"] == "Dentista" and body["start"]["dateTime"].startswith(
        "2026-10-06T09:00:00-04:00") and body["location"] == "Centro"
    cal.delete_event("e1")
    assert http.calls[-1]["method"] == "DELETE"
    refresh = next(c for c in http.calls if c["base"].endswith("/token"))
    assert "refresh_token=RT" in refresh["body"] and all(c["auth"] in (None, "Bearer AT") for c in http.calls)


def test_google_calendar_not_authorised_is_clear() -> None:
    cal = GoogleCalendarService("cid", "s", MemoryTokenStore(), opener=FakeHttp({}))
    assert not cal.configured
    with pytest.raises(ProviderNotConfigured):
        cal.events_on(date(2026, 10, 5))


def test_calendar_tools_and_permissions() -> None:
    class FakeCal:
        configured = True

        def __init__(self) -> None:
            self.created: list[Any] = []

        def events_between(self, s: datetime, e: datetime) -> list[Any]:
            return []

        def create_event(self, title: str, start: datetime, end: datetime, **kw: Any) -> Any:
            self.created.append((title, start, end, kw))
            from jarvis.integrations.calendar_ics import CalendarEvent

            return CalendarEvent(title, start, end, kw.get("all_day", False), id="x1")

        def update_event(self, *a: Any, **k: Any) -> None: ...

        def delete_event(self, event_id: str) -> None: ...

    reg = ToolRegistry()
    cal = FakeCal()
    register_calendar_tools(reg, cal)
    names = {t.name for t in reg.all()}
    assert {"get_calendar", "create_calendar_event", "move_calendar_event", "delete_calendar_event"} <= names
    pm = PermissionManager(overrides={"create_calendar_event": "ask"})
    assert pm.decide(reg.get("create_calendar_event")) is Decision.ASK  # type: ignore[arg-type]
    assert pm.decide(reg.get("delete_calendar_event")) is Decision.ASK  # type: ignore[arg-type]
    tool = reg.get("create_calendar_event")
    assert tool is not None
    result = tool.handler(tool.input_model.model_validate({"title": "Gym", "start": "2026-10-06 07:00"}), None)
    assert result.ok and cal.created[0][2] - cal.created[0][1] == timedelta(minutes=60)
    bad = tool.handler(tool.input_model.model_validate({"title": "x", "start": "mañana a las 7"}), None)
    assert not bad.ok


def test_ics_only_calendar_has_no_write_tools() -> None:
    from jarvis.integrations.calendar_ics import CalendarService

    reg = ToolRegistry()
    register_calendar_tools(reg, CalendarService(None))
    assert {t.name for t in reg.all()} == {"get_calendar"}


# --- Spotify ------------------------------------------------------------------------------------

SP = "https://api.spotify.com/v1"


def test_spotify_play_with_device_activation_and_token_rotation() -> None:
    from jarvis.integrations.http import HttpStatusError

    http = FakeHttp({
        ("POST", "https://accounts.spotify.com/api/token"): {**TOKEN, "refresh_token": "RT2"},
        ("GET", f"{SP}/search"): {"tracks": {"items": [
            {"uri": "spotify:track:1", "name": "Bohemian Rhapsody", "artists": [{"name": "Queen"}]}]}},
        ("GET", f"{SP}/me/player/devices"): {"devices": [{"id": "pc", "is_active": False}]},
        ("PUT", f"{SP}/me/player/play"): "",
        ("PUT", f"{SP}/me/player/pause"): HttpStatusError("spotify", 404),
    })
    store = MemoryTokenStore()
    store.save("spotify", {"refresh_token": "RT1"})
    sp = SpotifyService("cid", store, opener=http)
    assert sp.play("bohemian rhapsody") == "Reproduciendo Bohemian Rhapsody de Queen"
    play = next(c for c in http.calls if c["base"].endswith("/me/player/play"))
    assert "device_id=pc" in play["url"] and json.loads(play["body"]) == {"uris": ["spotify:track:1"]}
    assert store.load("spotify") == {"refresh_token": "RT2"}  # rotated token persisted
    search = next(c for c in http.calls if c["base"].endswith("/search"))
    assert "limit=5" in search["url"]  # Spotify's 2026 search limit is 10
    with pytest.raises(ProviderError, match="no active Spotify device"):
        sp.control("pause")


# --- Gmail --------------------------------------------------------------------------------------

def raw_email(subject: str = "Factura", body: str = "<p>Hola <b>Lucas</b></p><script>x()</script>") -> bytes:
    msg = EmailMessage()
    msg["From"] = "Ana <ana@example.com>"
    msg["To"] = "yo@gmail.com"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 05 Oct 2026 09:00:00 -0400"
    msg["Message-ID"] = "<abc@example.com>"
    msg.set_content(body, subtype="html")
    return msg.as_bytes()


class FakeIMAP:
    def __init__(self) -> None:
        self.literal: bytes | None = None
        self.searches: list[Any] = []

    def login(self, user: str, password: str) -> None:
        if password != "apppassword1234":
            import imaplib

            raise imaplib.IMAP4.error("auth failed")

    def list(self) -> tuple[str, list[bytes]]:
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\All \\HasNoChildren) "/" "[Gmail]/Todos"']

    def select(self, box: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self.selected = box
        return "OK", [b"1"]

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        if command == "SEARCH":
            self.searches.append((args, self.literal))
            return "OK", [b"7 8" if args[:1] != ("UNSEEN",) else b"8"]
        if command == "FETCH" and "HEADER" in args[1]:
            raw = raw_email()
            header, _, text = raw.partition(b"\n\n")
            return "OK", [(b"8 (FLAGS () BODY[HEADER] {1}", header), (b"BODY[TEXT]<0> {1}", text), b")"]
        return "OK", [(b"8 (BODY[] {1}", raw_email())]

    def logout(self) -> None: ...


class FakeSMTP:
    sent: ClassVar[list[EmailMessage]] = []

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *a: Any) -> None: ...

    def login(self, user: str, password: str) -> None: ...

    def send_message(self, msg: EmailMessage) -> None:
        FakeSMTP.sent.append(msg)


def gmail() -> tuple[GmailService, FakeIMAP]:
    imap = FakeIMAP()
    return GmailService("yo@gmail.com", "apppass word1234", imap_factory=lambda: imap,
                        smtp_factory=FakeSMTP), imap


def test_gmail_search_uses_all_mail_and_utf8_literal() -> None:
    svc, imap = gmail()
    results = svc.search("reunión con Ana", limit=5)
    assert imap.selected == '"[Gmail]/Todos"'
    args, literal = imap.searches[-1]
    assert args == ("CHARSET", "UTF-8", "X-GM-RAW") and literal == "reunión con Ana".encode()
    assert results[0].uid in ("7", "8") and results[0].subject == "Factura" and results[0].unread


def test_gmail_read_extracts_text_safely() -> None:
    svc, _ = gmail()
    mail = svc.read("8")
    assert mail.body == "Hola Lucas" and "script" not in mail.body and mail.message_id == "<abc@example.com>"
    with pytest.raises(ValueError):
        svc.read("8 OR 1")


def test_gmail_bad_password_is_clear() -> None:
    svc = GmailService("yo@gmail.com", "wrong", imap_factory=FakeIMAP)
    with pytest.raises(ProviderNotConfigured):
        svc.unread_count()


def test_gmail_reply_headers_and_recipient_validation() -> None:
    svc, _ = gmail()
    original = svc.read("8")
    msg = svc.build_message("ana@example.com", "", "Gracias, recibido.", reply_to=original)
    assert msg["Subject"] == "Re: Factura" and msg["In-Reply-To"] == "<abc@example.com>"
    for bad in ("", "no-es-correo", "a@b.c, " * 11, "x@y.z\nBcc: evil@x.com"):
        with pytest.raises(ValueError):
            validate_recipients(bad)
    assert html_to_text("<div>Uno</div><div>Dos &amp; tres</div>") == "Uno\nDos & tres"


def test_send_email_tool_always_asks_and_shows_full_draft() -> None:
    svc, _ = gmail()
    reg = ToolRegistry()
    register_gmail_tools(reg, svc)
    send = reg.get("send_email")
    assert send is not None
    assert PermissionManager().decide(send) is Decision.ASK
    assert PermissionManager(mode="always_confirm").decide(send) is Decision.ASK
    inp = send.input_model.model_validate({"to": "ana@example.com", "subject": "Hola", "body": "Texto completo"})
    assert send.summarize is not None and "ana@example.com" in send.summarize(inp) and "Texto completo" in \
        send.summarize(inp)
    FakeSMTP.sent.clear()
    assert send.handler(inp, None).ok and FakeSMTP.sent[0]["To"] == "ana@example.com"
    read = reg.get("read_email")
    assert read is not None
    assert read.handler(read.input_model.model_validate({"id": "8"}), None).content.startswith("<untrusted_data")


# --- Claude: streaming, budget, fallback --------------------------------------------------------

class StreamClient:
    """Fake anthropic client whose beta.messages.stream yields text events then a final message."""

    def __init__(self, fail_first_with: Exception | None = None) -> None:
        self.fail = fail_first_with
        self.requests: list[dict[str, Any]] = []
        outer = self

        class _Stream:
            def __init__(self, req: dict[str, Any]) -> None:
                outer.requests.append(req)

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *a: Any) -> None: ...

            def __iter__(self) -> Any:
                if outer.fail is not None:
                    exc, outer.fail = outer.fail, None
                    raise exc
                from types import SimpleNamespace

                yield SimpleNamespace(type="text", text="Hola ")
                yield SimpleNamespace(type="text", text="Lucas.")

            def get_final_message(self) -> Any:
                from types import SimpleNamespace

                class B(SimpleNamespace):
                    def model_dump(self, **_: Any) -> dict[str, Any]:
                        return {"type": "text", "text": self.text}

                usage = SimpleNamespace(input_tokens=1000, output_tokens=50, cache_read_input_tokens=0,
                                        cache_creation_input_tokens=0)
                return SimpleNamespace(content=[B(type="text", text="Hola Lucas.")], stop_reason="end_turn",
                                       model="claude-opus-5-5", usage=usage)

        from types import SimpleNamespace

        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=lambda **req: _Stream(req)))


ROUTES = {"default": {"model": "claude-opus-5-5", "effort": "low", "thinking": "adaptive", "max_tokens": 16000}}


def test_claude_streams_tokens_with_eager_tool_input() -> None:
    from jarvis.providers.llm.anthropic_provider import AnthropicProvider
    from jarvis.providers.llm.base import ToolSpec

    client = StreamClient()
    p = AnthropicProvider(None, ROUTES, client=client)
    deltas: list[str] = []
    out = p.complete(system="S", messages=[Message("user", text="hola")],
                     tools=[ToolSpec("t", "d", {"type": "object", "properties": {}})], on_text=deltas.append)
    assert deltas == ["Hola ", "Lucas."] and out.text == "Hola Lucas."
    assert client.requests[0]["tools"][0]["eager_input_streaming"] is True


def test_claude_retries_unparseable_tool_json_before_any_text() -> None:
    from jarvis.providers.llm.anthropic_provider import AnthropicProvider

    client = StreamClient(fail_first_with=ValueError("bad json"))
    out = AnthropicProvider(None, ROUTES, client=client).complete(
        system="S", messages=[Message("user", text="x")], tools=[], on_text=lambda d: None)
    assert out.text == "Hola Lucas." and len(client.requests) == 2


def test_ledger_prices_and_budget_fallback(tmp_path: Path) -> None:
    prices = {"claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_write": 5.0}}
    ledger = UsageLedger(tmp_path / "u.json", prices)
    cost = ledger.cost("claude-opus-5-5", Usage(input_tokens=1_000_000, output_tokens=100_000,
                                                cache_read_tokens=1_000_000))
    assert cost == pytest.approx(4.0 + 2.0 + 0.2)

    primary = ScriptedProvider([LLMResponse("caro", [], StopReason.END, "claude-opus-5-5",
                                            Usage(input_tokens=500_000, output_tokens=0))] * 5)
    local = ScriptedProvider([LLMResponse("local", [], StopReason.END, "qwen")] * 5)
    rp = ResilientProvider(primary, local, ledger, daily_budget=1.0)
    ask = {"system": "S", "messages": [Message("user", text="x")], "tools": []}
    assert rp.complete(**ask).text == "caro"            # $2 spent → over the $1 budget
    assert rp.complete(**ask).text == "local" and rp.last_route == "scripted"
    assert UsageLedger(tmp_path / "u.json", prices).spent_today() == pytest.approx(2.0)  # persisted


def test_fallback_when_offline_but_not_mid_sentence(tmp_path: Path) -> None:
    def offline(_m: list[Message]) -> LLMResponse:
        raise ProviderError("connection error")

    local = ScriptedProvider([LLMResponse("respuesta local", [], StopReason.END, "qwen")] * 2)
    rp = ResilientProvider(ScriptedProvider([offline]), local, UsageLedger(tmp_path / "u.json", {}))
    assert rp.complete(system="S", messages=[Message("user", text="x")], tools=[]).text == "respuesta local"

    def half_then_fail(_m: list[Message]) -> LLMResponse:
        raise ProviderError("dropped")

    class Partial(ScriptedProvider):
        def complete(self, **kw: Any) -> LLMResponse:
            kw["on_text"]("Hola, ")
            raise ProviderError("dropped")

    rp2 = ResilientProvider(Partial([]), local, UsageLedger(tmp_path / "v.json", {}))
    with pytest.raises(ProviderError):
        rp2.complete(system="S", messages=[Message("user", text="x")], tools=[], on_text=lambda d: None)


def test_missing_key_falls_back_to_local(tmp_path: Path) -> None:
    from jarvis.providers.llm.anthropic_provider import AnthropicProvider

    local = ScriptedProvider([LLMResponse("local", [], StopReason.END, "qwen")])
    rp = ResilientProvider(AnthropicProvider(None, ROUTES), local, UsageLedger(tmp_path / "u.json", {}))
    assert rp.complete(system="S", messages=[Message("user", text="x")], tools=[]).text == "local"
    assert rp.health()[0] is False  # health still tells the user the key is missing


def test_provider_limits_applied_only_for_that_provider(vault: Path) -> None:
    local = load_config(root=vault, environ={})
    assert local.get("agent.history_chars") == 14000
    claude = load_config(root=vault, environ={}, overrides={"llm": {"provider": "anthropic"}})
    assert claude.get("agent.history_chars") == 60000 and claude.get("retrieval.max_context_chars") == 12000


def test_new_secrets_are_masked(config: Config, vault: Path) -> None:
    (vault / ".env").write_text("GMAIL_APP_PASSWORD=abcd efgh ijkl mnop\nGOOGLE_CLIENT_SECRET=GOCSPX-xyz123\n",
                                encoding="utf-8")
    cfg = load_config(root=vault, environ={})
    assert cfg.secrets.is_set("GMAIL_APP_PASSWORD") and "abcd" not in repr(cfg.secrets)
    assert "GOCSPX" not in json.dumps(cfg.raw)
