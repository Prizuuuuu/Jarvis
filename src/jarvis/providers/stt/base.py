"""Speech-to-text interface. The core never imports a concrete STT engine."""

from __future__ import annotations

from typing import Protocol


class SpeechToTextProvider(Protocol):
    name: str
    sample_rate: int  # expected input: 16-bit signed little-endian mono PCM at this rate

    def transcribe(self, pcm: bytes, language: str | None = None) -> str: ...

    def health(self) -> tuple[bool, str]: ...

    def warmup(self) -> None:
        """Load models ahead of the first request (optional)."""
        ...
