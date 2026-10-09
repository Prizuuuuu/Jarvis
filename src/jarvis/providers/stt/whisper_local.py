"""Local Whisper (faster-whisper / CTranslate2). Audio never leaves the PC.

Runs on CPU with int8 by default: the GPU is occupied by the local LLM, and CPU int8 `small`
transcribes a short utterance in about a second on this class of laptop.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from jarvis.errors import ProviderNotConfigured

logger = logging.getLogger("jarvis.stt")


class WhisperLocalSTT:
    name = "whisper_local"
    sample_rate = 16000

    def __init__(
        self,
        model: str = "small",
        model_dir: Path | None = None,
        *,
        device: str = "cpu",
        compute_type: str = "int8",
        beam_size: int = 1,
        language: str = "es",
        cpu_threads: int = 0,
        hotwords: str = "JARVIS",
    ) -> None:
        self.hotwords = hotwords
        self.model_name = model
        self.model_dir = model_dir
        self.device = device
        self.compute_type = compute_type
        self.beam_size = beam_size
        self.language = language
        self.cpu_threads = cpu_threads
        self._model: Any = None
        self._lock = threading.Lock()

    def _source(self) -> str:
        if self.model_dir and (self.model_dir / "model.bin").is_file():
            return str(self.model_dir)
        return self.model_name  # faster-whisper downloads it from Hugging Face on first use

    def health(self) -> tuple[bool, str]:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return False, "faster-whisper no instalado (uv sync)"
        local = bool(self.model_dir and (self.model_dir / "model.bin").is_file())
        where = "descargado" if local else "se descargará al primer uso"
        return True, f"whisper {self.model_name} ({self.device}/{self.compute_type}), {where}"

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                try:
                    from faster_whisper import WhisperModel
                except ImportError as exc:
                    raise ProviderNotConfigured("faster-whisper not installed") from exc
                self._model = WhisperModel(
                    self._source(), device=self.device, compute_type=self.compute_type,
                    cpu_threads=self.cpu_threads,
                    download_root=str(self.model_dir.parent) if self.model_dir else None,
                )
            return self._model

    def warmup(self) -> None:
        self._load()

    def transcribe(self, pcm: bytes, language: str | None = None) -> str:
        import numpy as np

        if len(pcm) < self.sample_rate // 5:  # < 0.1 s of audio
            return ""
        audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        model = self._load()
        segments, _info = model.transcribe(
            audio, language=language or self.language, beam_size=self.beam_size,
            vad_filter=True, condition_on_previous_text=False,
            # Biases decoding towards names Whisper doesn't know ("JARVIS" otherwise becomes "Harvest").
            hotwords=self.hotwords or None,
        )
        return " ".join(seg.text.strip() for seg in segments).strip()
