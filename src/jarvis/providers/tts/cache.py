"""Bounded on-disk cache for synthesized audio: hash(text + voice + settings) → PCM.

Repeated phrases (greetings, confirmations, briefings) are spoken instantly and cost no credits.
Never stores secrets: the key is a hash of non-secret settings only.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator
from pathlib import Path

from jarvis.providers.tts.base import TextToSpeechProvider


class CachedTTS:
    def __init__(self, inner: TextToSpeechProvider, cache_dir: Path, max_mb: int = 200, settings: str = "") -> None:
        self.inner = inner
        self.name = f"{inner.name}+cache"
        self.sample_rate = inner.sample_rate
        self.dir = cache_dir
        self.max_bytes = max_mb * 1024 * 1024
        self.settings = settings
        self.dir.mkdir(parents=True, exist_ok=True)

    def key(self, text: str) -> str:
        raw = f"{self.inner.name}|{self.settings}|{self.sample_rate}|{text.strip()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def health(self) -> tuple[bool, str]:
        return self.inner.health()

    def synthesize(self, text: str, should_stop: Callable[[], bool] | None = None) -> Iterator[bytes]:
        path = self.dir / f"{self.key(text)}.pcm"
        if path.is_file():
            os.utime(path)  # LRU by mtime
            data = path.read_bytes()
            for i in range(0, len(data), 8192):
                if should_stop and should_stop():
                    return
                yield data[i : i + 8192]
            return
        parts: list[bytes] = []
        complete = True
        for chunk in self.inner.synthesize(text, should_stop):
            parts.append(chunk)
            yield chunk
        if should_stop and should_stop():
            complete = False
        if complete and parts:
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(b"".join(parts))
            tmp.replace(path)
            self.evict()

    def evict(self) -> int:
        files = sorted(self.dir.glob("*.pcm"), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in files)
        removed = 0
        while files and total > self.max_bytes:
            victim = files.pop(0)
            total -= victim.stat().st_size
            victim.unlink(missing_ok=True)
            removed += 1
        return removed

    def clear(self) -> None:
        for p in self.dir.glob("*.pcm"):
            p.unlink(missing_ok=True)
