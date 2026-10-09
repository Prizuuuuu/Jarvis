"""Voice turn orchestration: listen → transcribe → agent (streaming) → speak, with barge-in.

Shared by the CLI voice mode, the desktop app and the global hotkey. Owns no UI.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from jarvis.core.agent import Agent, AgentReply
from jarvis.core.session import SessionState
from jarvis.events import EventBus, EventType
from jarvis.providers.stt.base import SpeechToTextProvider
from jarvis.providers.tts.base import TextToSpeechProvider
from jarvis.voice.speech import AudioSink, Speaker

logger = logging.getLogger("jarvis.voice")


@dataclass
class VoiceTurn:
    transcript: str
    reply: AgentReply | None
    stt_ms: float
    ttfa_ms: float | None
    tts_error: str | None = None


class VoiceAssistant:
    def __init__(
        self,
        agent: Agent,
        bus: EventBus,
        stt: SpeechToTextProvider,
        tts: TextToSpeechProvider | None,
        recorder: Any,
        sink_factory: Callable[[], AudioSink],
        language: str = "es",
    ) -> None:
        self.agent = agent
        self.bus = bus
        self.stt = stt
        self.tts = tts
        self.recorder = recorder
        self.sink_factory = sink_factory
        self.language = language
        self._speaker: Speaker | None = None
        self._cancel = threading.Event()
        self._sink: AudioSink | None = None
        self._lock = threading.Lock()

    @property
    def session_id(self) -> str:
        return self.agent.session.id

    # --- listening ----------------------------------------------------------------------------

    def start_listening(self) -> None:
        """Push-to-talk press. Interrupts any ongoing speech first (barge-in)."""
        self.interrupt()
        self.agent.session.set_state(SessionState.LISTENING)
        self.bus.emit(EventType.VOICE_STARTED, self.session_id)
        self.recorder.start()

    def stop_listening(self) -> tuple[str, float]:
        pcm = self.recorder.stop()
        return self.transcribe(pcm)

    def listen_hands_free(self, **kwargs: Any) -> tuple[str, float]:
        self.interrupt()
        self.agent.session.set_state(SessionState.LISTENING)
        self.bus.emit(EventType.VOICE_STARTED, self.session_id)
        pcm = self.recorder.record_until_silence(**kwargs)
        return self.transcribe(pcm)

    def transcribe(self, pcm: bytes) -> tuple[str, float]:
        self.agent.session.set_state(SessionState.THINKING)
        start = time.perf_counter()
        text = self.stt.transcribe(pcm, self.language) if pcm else ""
        ms = round((time.perf_counter() - start) * 1000, 1)
        self.bus.emit(EventType.VOICE_TRANSCRIBED, self.session_id, chars=len(text),
                      audio_s=round(len(pcm) / 2 / self.stt.sample_rate, 2), latency_ms=ms)
        if not text:
            self.agent.session.set_state(SessionState.IDLE)
        return text, ms

    # --- responding ---------------------------------------------------------------------------

    def respond(self, text: str, speak: bool = True, on_text: Callable[[str], None] | None = None) -> VoiceTurn:
        """Run the agent and speak the answer as it streams. Blocks until speech ends or is interrupted."""
        with self._lock:
            self._cancel = threading.Event()
            speaker = self._new_speaker() if speak and self.tts else None
            self._speaker = speaker

        def stream(delta: str) -> None:
            if speaker is not None:
                if self.agent.session.state is not SessionState.SPEAKING and speaker.first_audio_ms is not None:
                    self.agent.session.set_state(SessionState.SPEAKING)
                speaker.feed(delta)
            if on_text is not None:
                on_text(delta)

        reply = self.agent.run(text, on_text=stream, cancel=self._cancel, channel="voice" if speak else "text")
        tts_error = None
        if speaker is not None:
            if reply.cancelled:
                speaker.stop()
            else:
                speaker.finish()
                self.agent.session.set_state(SessionState.SPEAKING)
                speaker.wait()
            if speaker.error is not None:
                tts_error = type(speaker.error).__name__
        self.agent.session.set_state(SessionState.IDLE)
        return VoiceTurn(text, reply, 0.0, speaker.first_audio_ms if speaker else None, tts_error)

    def say(self, text: str) -> float | None:
        """Speak fixed text (notifications, briefings) without involving the LLM."""
        if self.tts is None:
            return None
        with self._lock:
            speaker = self._new_speaker()
            self._speaker = speaker
        self.agent.session.set_state(SessionState.SPEAKING)
        speaker.say(text)
        speaker.wait()
        self.agent.session.set_state(SessionState.IDLE)
        return speaker.first_audio_ms

    def interrupt(self) -> None:
        """Stop generation and speech immediately."""
        self._cancel.set()
        with self._lock:
            if self._speaker is not None:
                self._speaker.stop()
                self._speaker = None

    def _new_speaker(self) -> Speaker:
        if self._sink is None:
            self._sink = self.sink_factory()
        assert self.tts is not None

        def on_event(name: str, data: dict[str, Any]) -> None:
            mapping = {"tts_started": EventType.TTS_STARTED, "tts_finished": EventType.TTS_FINISHED,
                       "tts_error": EventType.ERROR}
            self.bus.emit(mapping[name], self.session_id, **data)

        return Speaker(self.tts, self._sink, on_event)

    def close(self) -> None:
        self.interrupt()
        close = getattr(self._sink, "close", None)
        if callable(close):
            close()
