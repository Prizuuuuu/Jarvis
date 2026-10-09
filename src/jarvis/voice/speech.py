"""Streaming speech output: LLM text deltas → sentences → TTS chunks → speaker.

Time-to-first-audio is one sentence of generation + the TTS first chunk, instead of the whole answer.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
import unicodedata
from collections.abc import Callable
from typing import Any, Protocol

from jarvis.providers.tts.base import TextToSpeechProvider

logger = logging.getLogger("jarvis.speech")

_SENTENCE_END = re.compile(r"(?<=[.!?…:;])\s+|\n+")
_MD = [
    (re.compile(r"```.*?```", re.DOTALL), " "),
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), " "),
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\[\[([^\]|]+\|)?([^\]]+)\]\]"), r"\2"),
    (re.compile(r"^\s{0,3}#{1,6}\s*", re.MULTILINE), ""),
    (re.compile(r"^\s*[-*+]\s+(\[[ xX]\]\s*)?", re.MULTILINE), ""),
    (re.compile(r"^\s*\d+[.)]\s+", re.MULTILINE), ""),
    (re.compile(r"[*_~]{1,3}"), ""),
    (re.compile(r"[ \t]*—[ \t]*"), ", "),
    (re.compile(r"[ \t]+"), " "),
]


def speakable(text: str) -> str:
    """Strip Markdown and emoji so the voice doesn't read asterisks, links, bullets or symbols."""
    text = "".join(c for c in text if unicodedata.category(c) not in ("So", "Cs", "Co") and c != "️")
    for pattern, repl in _MD:
        text = pattern.sub(repl, text)
    return text.strip()


class SentenceSplitter:
    """Accumulates streamed text and releases complete sentences (min length avoids choppy audio)."""

    def __init__(self, min_chars: int = 24) -> None:
        self.min_chars = min_chars
        self.buf = ""

    def feed(self, delta: str) -> list[str]:
        self.buf += delta
        out: list[str] = []
        while True:
            match = None
            for m in _SENTENCE_END.finditer(self.buf):
                if m.start() >= self.min_chars:
                    match = m
                    break
            if match is None:
                return out
            sentence, self.buf = self.buf[: match.start()], self.buf[match.end():]
            if sentence.strip():
                out.append(sentence.strip())

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []


class AudioSink(Protocol):
    def write(self, pcm: bytes) -> None: ...
    def wait(self, timeout: float | None = None) -> bool: ...
    def stop(self) -> None: ...


class Speaker:
    """Speaks streamed text. One worker thread synthesizes sentence by sentence while audio plays."""

    def __init__(
        self,
        tts: TextToSpeechProvider,
        sink: AudioSink,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.tts = tts
        self.sink = sink
        self.on_event = on_event or (lambda name, data: None)
        self.splitter = SentenceSplitter()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop = threading.Event()
        self._started_at: float | None = None
        self._first_audio_ms: float | None = None
        self.error: Exception | None = None
        self._worker = threading.Thread(target=self._run, name="jarvis-tts", daemon=True)
        self._worker.start()

    def feed(self, delta: str) -> None:
        if self._stop.is_set():
            return
        if self._started_at is None:
            self._started_at = time.perf_counter()
        for sentence in self.splitter.feed(delta):
            self._enqueue(sentence)

    def say(self, text: str) -> None:
        self.feed(text)
        self.finish()

    def finish(self) -> None:
        for sentence in self.splitter.flush():
            self._enqueue(sentence)
        self._queue.put(None)

    def _enqueue(self, sentence: str) -> None:
        clean = speakable(sentence)
        if clean and re.search(r"\w", clean):
            self._queue.put(clean)

    def wait(self, timeout: float | None = None) -> None:
        """Block until everything queued has been spoken (or stop() was called)."""
        self._worker.join(timeout)
        if not self._stop.is_set():
            self.sink.wait(timeout)

    def stop(self) -> None:
        """Barge-in: drop pending sentences, abort the current download and silence the speaker."""
        self._stop.set()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self._queue.put(None)
        self.sink.stop()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def first_audio_ms(self) -> float | None:
        return self._first_audio_ms

    def _run(self) -> None:
        while True:
            sentence = self._queue.get()
            if sentence is None or self._stop.is_set():
                break
            try:
                for chunk in self.tts.synthesize(sentence, should_stop=self._stop.is_set):
                    if self._stop.is_set():
                        break
                    if self._first_audio_ms is None and self._started_at is not None:
                        self._first_audio_ms = round((time.perf_counter() - self._started_at) * 1000, 1)
                        self.on_event("tts_started", {"ttfa_ms": self._first_audio_ms})
                    self.sink.write(chunk)
            except Exception as exc:  # report once; the text answer is still shown
                logger.warning("tts failed", extra={"fields": {"error": type(exc).__name__, "detail": str(exc)}})
                self.error = exc
                self.on_event("tts_error", {"error": type(exc).__name__})
                break
        self.on_event("tts_finished", {"stopped": self._stop.is_set()})
