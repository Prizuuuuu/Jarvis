"""Optional hands-free mode: say "Jarvis …" and it answers. Off by default.

Implementation is deliberately simple and private: a local voice-activity loop captures each
utterance and the local Whisper model transcribes it; only utterances that start with the wake word
become commands. Nothing is sent anywhere unless a command is recognised (and then only what a
normal turn would send). Costs some CPU while enabled.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.ui.controller import JarvisApp

logger = logging.getLogger("jarvis.wakeword")

# Trailing separators after the name are dropped; an opening ¿/¡ belongs to the command.
WAKE_RE = re.compile(r"^\W*(?:oye\W+|hey\W+|ok\W+|hola\W+)?(?:jarvis|yarvis|harvis|jarbis|jervis)\b[\s,.:!?]*",
                     re.IGNORECASE)


def split_wake(text: str) -> tuple[bool, str]:
    """('Jarvis, ¿qué hora es?') → (True, '¿qué hora es?')."""
    match = WAKE_RE.match(text.strip())
    if not match:
        return False, ""
    return True, text.strip()[match.end():].strip()


class WakeWordListener:
    def __init__(self, app: JarvisApp) -> None:
        self.app = app
        self._stop = threading.Event()
        self._pause = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="jarvis-wakeword", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._pause.set()

    def pause(self) -> None:
        """Push-to-talk took the mic: abort the current passive capture."""
        self._pause.set()

    def _enabled(self) -> bool:
        s = self.app.settings
        return bool(s.get("wakeword")) and not s.get("muted") and self.app.state == "idle" and not self.app.busy

    def _run(self) -> None:
        from jarvis.voice.audio import Recorder

        while not self._stop.is_set():
            if not self._enabled():
                time.sleep(0.3)
                continue
            va = self.app.voice()
            if va is None:
                time.sleep(2)
                continue
            self._pause.clear()
            audio = self.app.config.get("voice.audio", {}) or {}
            recorder = Recorder(va.stt.sample_rate, audio.get("input_device"))
            try:
                pcm = recorder.record_until_silence(silence_seconds=0.8, max_seconds=15, start_timeout=10,
                                                    cancel=self._pause)
            except Exception as exc:
                logger.warning("wake capture failed", extra={"fields": {"error": type(exc).__name__}})
                time.sleep(3)
                continue
            if not pcm or not self._enabled():
                continue
            text = va.stt.transcribe(pcm)
            heard, command = split_wake(text)
            if not heard:
                continue
            self.app.hub.publish("wakeword")
            if not command:
                va.say("¿Sí?")
                pcm = recorder.record_until_silence(silence_seconds=1.0, max_seconds=20, start_timeout=6)
                command = va.stt.transcribe(pcm) if pcm else ""
            if command:
                self.app.hub.publish("transcript", text=command, latency_ms=0)
                self.app.run_voice_command(command)
