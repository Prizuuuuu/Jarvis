"""Text-to-speech interface. The core never imports a concrete TTS vendor."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Protocol


class TextToSpeechProvider(Protocol):
    name: str
    sample_rate: int  # output is 16-bit signed little-endian mono PCM at this rate

    def synthesize(self, text: str, should_stop: Callable[[], bool] | None = None) -> Iterator[bytes]:
        """Yield PCM chunks as soon as they are available. Stops early when `should_stop()` is true."""
        ...

    def health(self) -> tuple[bool, str]:
        """Configuration check only. Must not spend credits."""
        ...
