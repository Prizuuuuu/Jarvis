"""Application controller shared by the desktop UI, tray, hotkey, proactive engine and Telegram.

It owns one Runtime and (lazily) one VoiceAssistant, runs turns on a worker thread so no UI ever
blocks, turns tool confirmations into UI prompts, and fans out events to any number of listeners.
"""

from __future__ import annotations

import contextlib
import itertools
import logging
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from jarvis.app import Runtime, build_runtime
from jarvis.config import Config
from jarvis.core.session import SessionState
from jarvis.errors import JarvisError
from jarvis.events import Event, EventType
from jarvis.i18n import t
from jarvis.integrations.weather import WeatherService
from jarvis.providers.llm.base import LLMProvider
from jarvis.tools.base import Tool

logger = logging.getLogger("jarvis.app")

# Event types forwarded to UIs (metadata only; never note content).
_FORWARDED = {
    EventType.STATE_CHANGED, EventType.TOOL_CALLED, EventType.TOOL_FINISHED, EventType.CONTEXT_RETRIEVED,
    EventType.VOICE_TRANSCRIBED, EventType.TTS_STARTED, EventType.TTS_FINISHED, EventType.LLM_CALLED,
}


class EventHub:
    """Fan-out of UI events to subscribers (one queue each). Slow subscribers drop events, never block."""

    def __init__(self) -> None:
        self._subs: list[queue.Queue[dict[str, Any]]] = []
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, kind: str, **data: Any) -> None:
        event = {"id": next(self._ids), "type": kind, "ts": time.time(), **data}
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            with contextlib.suppress(queue.Full):
                q.put_nowait(event)


@dataclass
class ChatEntry:
    role: str          # user | assistant | system
    text: str
    ts: float = field(default_factory=time.time)
    channel: str = "text"
    tools: list[str] = field(default_factory=list)


@dataclass
class PendingConfirmation:
    id: str
    tool: str
    risk: str
    summary: str
    done: threading.Event = field(default_factory=threading.Event)
    approved: bool = False


class JarvisApp:
    def __init__(
        self,
        config: Config | None = None,
        *,
        llm: LLMProvider | None = None,
        voice_factory: Callable[[Runtime], Any] | None = None,
        confirm_timeout: float = 120.0,
    ) -> None:
        self.hub = EventHub()
        self.rt = build_runtime(config, llm=llm, confirmer=self._confirm)
        self.config = self.rt.config
        self.lang = self.config.language
        self.rt.bus.subscribe(self._forward)
        self.started_at = time.time()
        self.sessions = 1
        self.commands = 0
        self.transcript: list[ChatEntry] = []
        self.settings: dict[str, Any] = {"speak": bool(self.config.get("voice.enabled", True)), "muted": False}
        self.confirm_timeout = confirm_timeout
        self._confirm_ids = itertools.count(1)
        self._pending: dict[str, PendingConfirmation] = {}
        self._turn: threading.Thread | None = None
        self._turn_lock = threading.Lock()
        self._voice: Any = None
        self._voice_factory = voice_factory
        self._voice_lock = threading.Lock()
        self._voice_error: str | None = None
        wcfg = self.config.get("weather", {}) or {}
        self.weather = WeatherService(
            str(wcfg.get("city") or ""), wcfg.get("latitude"), wcfg.get("longitude"), language=self.lang,
        )
        self.notifier: Callable[[str, str], None] | None = None  # desktop toast hook (tray)
        self.extra_notifiers: list[Callable[[str, str, str], None]] = []  # e.g. Telegram
        self.proactive: Any = None  # ProactiveEngine when running inside the desktop app

    # --- events -------------------------------------------------------------------------------

    def _forward(self, event: Event) -> None:
        if event.type in _FORWARDED:
            self.hub.publish(event.type.value, **event.data)

    @property
    def state(self) -> str:
        return self.rt.session.state.value

    @property
    def busy(self) -> bool:
        return self._turn is not None and self._turn.is_alive()

    # --- voice --------------------------------------------------------------------------------

    def voice(self) -> Any:
        """The VoiceAssistant, created on first use (loads audio libs and Whisper)."""
        with self._voice_lock:
            if self._voice is None and self._voice_error is None:
                try:
                    if self._voice_factory is None:
                        from jarvis.voice.factory import build_voice

                        self._voice_factory = build_voice
                    self._voice = self._voice_factory(self.rt)
                except Exception as exc:
                    self._voice_error = f"{type(exc).__name__}: {exc}"
                    logger.warning("voice unavailable", extra={"fields": {"error": self._voice_error}})
            return self._voice

    def warmup_llm(self) -> None:
        warm = getattr(self.rt.llm, "warmup", None)
        if callable(warm):
            try:
                warm()
            except Exception as exc:
                logger.info("llm warmup skipped", extra={"fields": {"error": type(exc).__name__}})

    def warmup_voice(self) -> None:
        va = self.voice()
        if va is not None:
            try:
                va.stt.warmup()
            except Exception as exc:
                logger.warning("stt warmup failed", extra={"fields": {"error": type(exc).__name__}})

    def voice_start(self) -> bool:
        va = self.voice()
        if va is None:
            self.hub.publish("error", message=t("app.voice_unavailable", self.lang))
            return False
        if self.busy:
            self.interrupt()
            if self._turn is not None:
                self._turn.join(3)
        try:
            va.start_listening()
        except Exception as exc:
            logger.warning("mic start failed", extra={"fields": {"error": type(exc).__name__}})
            self.hub.publish("error", message=t("app.mic_failed", self.lang))
            self.rt.session.set_state(SessionState.IDLE)
            return False
        self._start_level_meter()
        return True

    def voice_stop(self) -> None:
        va = self.voice()
        if va is None or not va.recorder.active:
            return

        def work() -> None:
            text, ms = va.stop_listening()
            if not text:
                self.hub.publish("transcript", text="", latency_ms=ms)
                return
            self.hub.publish("transcript", text=text, latency_ms=ms)
            self._run_turn(text, speak=True, channel="voice")

        self._spawn(work)

    def run_voice_command(self, text: str) -> None:
        """A spoken command captured outside push-to-talk (wake word)."""
        self._spawn(lambda: self._run_turn(text, speak=True, channel="voice"))
        if self._turn is not None:
            self._turn.join()

    def _start_level_meter(self) -> None:
        def loop() -> None:
            va = self._voice
            while va is not None and self.state in ("listening", "speaking", "thinking"):
                mic = getattr(va.recorder, "level", 0.0) if va.recorder.active else 0.0
                spk = getattr(getattr(va, "_sink", None), "level", 0.0)
                self.hub.publish("level", mic=round(min(1.0, mic / 6000), 3), speaker=round(min(1.0, spk / 6000), 3))
                time.sleep(0.07)

        threading.Thread(target=loop, name="jarvis-levels", daemon=True).start()

    # --- turns --------------------------------------------------------------------------------

    def send_message(self, text: str, speak: bool | None = None) -> bool:
        text = text.strip()
        if not text:
            return False
        if self.busy:
            self.interrupt()
            if self._turn is not None:
                self._turn.join(3)
        speak = self.settings["speak"] if speak is None else speak
        self._spawn(lambda: self._run_turn(text, speak=speak, channel="text"))
        return True

    def _spawn(self, fn: Callable[[], None]) -> None:
        with self._turn_lock:
            self._turn = threading.Thread(target=self._guard(fn), name="jarvis-turn", daemon=True)
            self._turn.start()

    def _guard(self, fn: Callable[[], None]) -> Callable[[], None]:
        def run() -> None:
            try:
                fn()
            except JarvisError as exc:
                logger.warning("turn failed", extra={"fields": {"code": exc.code, "detail": exc.detail}})
                what = f"LLM ({self.rt.llm.name})"
                self.hub.publish("error", message=t(exc.code, self.lang, what=what, missing=exc.detail))
                self.rt.session.set_state(SessionState.IDLE)
            except Exception:
                logger.exception("turn crashed")
                self.hub.publish("error", message=t("error.unexpected", self.lang))
                self.rt.session.set_state(SessionState.IDLE)

        return run

    def _run_turn(self, text: str, *, speak: bool, channel: str) -> None:
        self.commands += 1
        self.transcript.append(ChatEntry("user", text, channel=channel))
        self.hub.publish("user", text=text, channel=channel)
        self.hub.publish("assistant_start")

        def on_delta(delta: str) -> None:
            self.hub.publish("delta", text=delta)

        va = self.voice() if speak and not self.settings.get("muted") else None
        if va is not None:
            self._start_level_meter()
            turn = va.respond(text, speak=True, on_text=on_delta)
            reply = turn.reply
            if turn.tts_error:
                self.hub.publish("error", message=t("voice.tts_failed", self.lang))
        else:
            reply = self.rt.agent.run(text, on_text=on_delta, channel=channel)
        if reply is None:
            return
        self.transcript.append(ChatEntry("assistant", reply.text, tools=reply.tools_used))
        remembered = "remember" in reply.tools_used
        self.hub.publish("assistant", text=reply.text, tools=reply.tools_used, cancelled=reply.cancelled,
                         remembered=remembered)

    def ask_sync(self, text: str, channel: str = "text") -> str:
        """Blocking turn without voice (Telegram, briefings). Serialised with UI turns."""
        if self.busy and self._turn is not None:
            self._turn.join(120)
        with self._turn_lock:
            self.commands += 1
            self.transcript.append(ChatEntry("user", text, channel=channel))
            self.hub.publish("user", text=text, channel=channel)
            reply = self.rt.agent.run(text, channel=channel)
            self.transcript.append(ChatEntry("assistant", reply.text, tools=reply.tools_used))
            self.hub.publish("assistant", text=reply.text, tools=reply.tools_used, cancelled=False,
                             remembered="remember" in reply.tools_used)
            return reply.text

    def interrupt(self) -> None:
        va = self._voice
        if va is not None:
            va.interrupt()
        for pending in list(self._pending.values()):
            pending.approved = False
            pending.done.set()

    def speak(self, text: str) -> None:
        """Say fixed text (notifications/briefings) without the LLM."""
        va = self.voice()
        if va is None or self.settings.get("muted"):
            return
        self._spawn(lambda: va.say(text))

    def clear(self) -> None:
        self.interrupt()
        self.rt.session.clear()
        self.transcript.clear()
        self.sessions += 1
        self.hub.publish("cleared")

    def export_markdown(self) -> str:
        name = self.config.get("assistant.name", "JARVIS")
        lines = [f"# Conversación con {name} — {datetime.now():%Y-%m-%d %H:%M}", ""]
        for entry in self.transcript:
            who = "Tú" if entry.role == "user" else name
            stamp = datetime.fromtimestamp(entry.ts).strftime("%H:%M")
            lines.append(f"**{who}** ({stamp}): {entry.text}")
            lines.append("")
        return "\n".join(lines)

    # --- confirmations ------------------------------------------------------------------------

    def _confirm(self, tool: Tool, _parsed: Any, summary: str) -> bool:
        pending = PendingConfirmation(str(next(self._confirm_ids)), tool.name, tool.risk.value, summary)
        self._pending[pending.id] = pending
        previous = self.rt.session.state
        self.rt.session.set_state(SessionState.WAITING_CONFIRMATION)
        self.hub.publish("confirm", id=pending.id, tool=tool.name, risk=tool.risk.value, summary=summary)
        if self.notifier:
            self.notifier(t("app.confirm_title", self.lang), summary)
        approved = pending.done.wait(self.confirm_timeout) and pending.approved
        self._pending.pop(pending.id, None)
        self.hub.publish("confirm_done", id=pending.id, approved=approved)
        self.rt.session.set_state(previous)
        return approved

    def resolve_confirmation(self, confirm_id: str, approved: bool) -> bool:
        pending = self._pending.get(confirm_id)
        if pending is None:
            return False
        pending.approved = approved
        pending.done.set()
        return True

    # --- notifications ------------------------------------------------------------------------

    def notify(self, title: str, body: str, priority: str = "medium", speak: bool = False) -> None:
        self.rt.bus.emit(EventType.NOTIFICATION, self.rt.session.id, priority=priority, title=title)
        self.hub.publish("notification", title=title, body=body, priority=priority)
        if self.notifier:
            self.notifier(title, body)
        for extra in self.extra_notifiers:
            try:
                extra(title, body, priority)
            except Exception:
                logger.exception("extra notifier failed")
        if speak:
            self.speak(body)

    # --- status -------------------------------------------------------------------------------

    def stats(self) -> dict[str, Any]:
        import psutil

        vm = psutil.virtual_memory()
        disk = psutil.disk_usage(str(self.config.vault_root.anchor or self.config.vault_root))
        return {
            "cpu": psutil.cpu_percent(interval=None), "ram_used_gb": round(vm.used / 1e9, 1),
            "ram_percent": vm.percent, "disk_used_gb": round(disk.used / 1e9), "disk_total_gb": round(disk.total / 1e9),
            "disk_percent": disk.percent, "uptime_s": int(time.time() - self.started_at),
            "sessions": self.sessions, "commands": self.commands,
        }

    def snapshot(self) -> dict[str, Any]:
        """Everything a freshly opened UI needs to render."""
        llm_ok, llm_detail = self.rt.llm.health()
        return {
            "name": self.config.get("assistant.name", "JARVIS"), "language": self.lang, "state": self.state,
            "settings": self.settings, "llm": {"ok": llm_ok, "detail": llm_detail, "provider": self.rt.llm.name},
            "voice_error": self._voice_error, "hotkey": self.config.get("desktop.hotkey", ""),
            "transcript": [vars(e) for e in self.transcript[-100:]],
            "pending": [{"id": p.id, "tool": p.tool, "risk": p.risk, "summary": p.summary}
                        for p in self._pending.values()],
            "weather_configured": self.weather.configured,
        }

    def close(self) -> None:
        self.interrupt()
        if self._voice is not None:
            self._voice.close()
        self.rt.close()
