"""Microphone capture and speaker playback (sounddevice / PortAudio).

Audio format everywhere in JARVIS: 16-bit signed little-endian mono PCM. Devices that can't open at
the requested rate are opened at their native rate and resampled here.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any

import numpy as np

logger = logging.getLogger("jarvis.audio")


def resample(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate or not pcm:
        return pcm
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    n_out = max(1, round(len(samples) * dst_rate / src_rate))
    x_old = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n_out, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.int16).tobytes()


def rms(pcm: bytes) -> float:
    if not pcm:
        return 0.0
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples)))


def _device(spec: Any) -> Any:
    """Config value → sounddevice device: None (Windows default), index, or name substring."""
    if spec in (None, "", "default"):
        return None
    if isinstance(spec, int) or (isinstance(spec, str) and spec.isdigit()):
        return int(spec)
    return spec


class Recorder:
    """Push-to-talk recorder: start() … stop() → PCM at `rate`. Also supports voice-activity stop."""

    def __init__(self, rate: int = 16000, device: Any = None, block_ms: int = 30) -> None:
        self.rate = rate
        self.device = _device(device)
        self.block_ms = block_ms
        self._frames: list[bytes] = []
        self._stream: Any = None
        self._stream_rate = rate
        self._lock = threading.Lock()
        self.level = 0.0  # last block RMS, for UI meters

    def _callback(self, indata: Any, frames: int, time_info: Any, status: Any) -> None:
        data = bytes(indata)
        with self._lock:
            self._frames.append(data)
        self.level = rms(data)

    def start(self) -> None:
        import sounddevice as sd

        self._frames = []
        for rate in (self.rate, None):
            try:
                stream_rate = rate or int(sd.query_devices(self.device, "input")["default_samplerate"])
                self._stream = sd.RawInputStream(
                    samplerate=stream_rate, channels=1, dtype="int16", device=self.device,
                    blocksize=int(stream_rate * self.block_ms / 1000), callback=self._callback,
                )
                self._stream_rate = stream_rate
                self._stream.start()
                return
            except Exception:
                if rate is None:
                    raise
                logger.info("mic rejected %s Hz, using native rate", rate)

    def stop(self) -> bytes:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        with self._lock:
            pcm = b"".join(self._frames)
            self._frames = []
        return resample(pcm, self._stream_rate, self.rate)

    @property
    def active(self) -> bool:
        return self._stream is not None

    def snapshot(self) -> bytes:
        with self._lock:
            return b"".join(self._frames)

    def record_until_silence(
        self,
        *,
        silence_seconds: float = 1.0,
        max_seconds: float = 30.0,
        start_timeout: float = 8.0,
        cancel: threading.Event | None = None,
    ) -> bytes:
        """Hands-free capture: waits for speech, stops after `silence_seconds` of quiet."""
        self.start()
        try:
            started = time.monotonic()
            noise: list[float] = []
            speaking_since: float | None = None
            last_voice = started
            while True:
                time.sleep(self.block_ms / 1000)
                now = time.monotonic()
                if cancel is not None and cancel.is_set():
                    break
                level = self.level
                if now - started < 0.3:
                    noise.append(level)
                    continue
                threshold = max(400.0, 3.0 * (sum(noise) / len(noise) if noise else 0.0))
                if level > threshold:
                    speaking_since = speaking_since or now
                    last_voice = now
                if speaking_since is None and now - started > start_timeout:
                    break
                if speaking_since is not None and now - last_voice > silence_seconds:
                    break
                if now - started > max_seconds:
                    break
            pcm = self.stop()
            return pcm if speaking_since is not None else b""
        except Exception:
            if self.active:
                self.stop()
            raise


class Player:
    """Streaming PCM player. write() never blocks; stop() silences immediately (barge-in)."""

    def __init__(self, rate: int = 24000, device: Any = None) -> None:
        self.rate = rate
        self.device = _device(device)
        self._buf: deque[bytes] = deque()
        self._pending = b""
        self._lock = threading.Lock()
        self._stream: Any = None
        self._stream_rate = rate
        self._idle = threading.Event()
        self._idle.set()
        self.level = 0.0

    def _ensure_stream(self) -> None:
        if self._stream is not None:
            return
        import sounddevice as sd

        for rate in (self.rate, None):
            try:
                stream_rate = rate or int(sd.query_devices(self.device, "output")["default_samplerate"])
                self._stream = sd.RawOutputStream(
                    samplerate=stream_rate, channels=1, dtype="int16", device=self.device,
                    callback=self._callback, blocksize=int(stream_rate * 0.02),
                )
                self._stream_rate = stream_rate
                self._stream.start()
                return
            except Exception:
                if rate is None:
                    raise
                logger.info("speaker rejected %s Hz, using native rate", rate)

    def _callback(self, outdata: Any, frames: int, time_info: Any, status: Any) -> None:
        need = frames * 2
        out = bytearray()
        with self._lock:
            out += self._pending
            while len(out) < need and self._buf:
                out += self._buf.popleft()
            self._pending = bytes(out[need:])
            empty = not self._buf and not self._pending
        chunk = bytes(out[:need])
        self.level = rms(chunk)
        outdata[:] = chunk + b"\x00" * (need - len(chunk))
        if empty and len(chunk) < need:
            self._idle.set()

    def write(self, pcm: bytes) -> None:
        if not pcm:
            return
        self._ensure_stream()
        data = resample(pcm, self.rate, self._stream_rate)
        with self._lock:
            self._buf.append(data)
            self._idle.clear()

    def wait(self, timeout: float | None = None) -> bool:
        return self._idle.wait(timeout)

    def stop(self) -> None:
        with self._lock:
            self._buf.clear()
            self._pending = b""
        self._idle.set()
        self.level = 0.0

    def close(self) -> None:
        self.stop()
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    @property
    def playing(self) -> bool:
        return not self._idle.is_set()
