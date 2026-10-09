"""Fish Audio TTS over its REST API (POST https://api.fish.audio/v1/tts, chunked streaming).

Verified against docs.fish.audio (2026-10): Bearer auth, optional `model` header
(`s2.1-pro-free` is the free developer tier), body fields text / reference_id / format / sample_rate /
latency / normalize / prosody.speed. `pcm` = 16-bit mono, so no decoder is needed.
Sends only the text being spoken; the API key never leaves the request header.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

from jarvis.errors import ProviderError, ProviderNotConfigured

logger = logging.getLogger("jarvis.tts")

API_URL = "https://api.fish.audio/v1/tts"
SUPPORTED_RATES = (8000, 16000, 24000, 32000, 44100)
CHUNK_BYTES = 4096


class FishAudioTTS:
    name = "fish_audio"

    def __init__(
        self,
        api_key: str | None,
        voice_id: str | None,
        *,
        model: str = "s2.1-pro-free",
        sample_rate: int = 24000,
        speed: float = 1.0,
        latency: str = "balanced",
        timeout_seconds: float = 30.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        if sample_rate not in SUPPORTED_RATES:
            raise ValueError(f"unsupported Fish Audio sample rate: {sample_rate}")
        self._api_key = api_key
        self.voice_id = voice_id or None
        self.model = model
        self.sample_rate = sample_rate
        self.speed = speed
        self.latency = latency
        self.timeout = timeout_seconds
        self._open = opener or urllib.request.urlopen

    def health(self) -> tuple[bool, str]:
        if not self._api_key:
            return False, "FISH_API_KEY no configurada"
        voice = self.voice_id or "voz por defecto"
        return True, f"model={self.model}, voice={voice[:8]}…" if self.voice_id else f"model={self.model}, {voice}"

    def build_request(self, text: str) -> tuple[dict[str, str], dict[str, Any]]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "model": self.model,
        }
        body: dict[str, Any] = {
            "text": text,
            "format": "pcm",
            "sample_rate": self.sample_rate,
            "latency": self.latency,
            "normalize": True,
            "prosody": {"speed": self.speed},
        }
        if self.voice_id:
            body["reference_id"] = self.voice_id
        return headers, body

    def synthesize(self, text: str, should_stop: Callable[[], bool] | None = None) -> Iterator[bytes]:
        if not self._api_key:
            raise ProviderNotConfigured("missing FISH_API_KEY")
        headers, body = self.build_request(text)
        req = urllib.request.Request(API_URL, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with self._open(req, timeout=self.timeout) as resp:
                carry = b""
                while True:
                    if should_stop and should_stop():
                        return
                    chunk = resp.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    data = carry + chunk
                    # Keep whole 16-bit samples only; a split sample would be audible noise.
                    cut = len(data) - (len(data) % 2)
                    carry = data[cut:]
                    if cut:
                        yield data[:cut]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            if exc.code == 401:
                raise ProviderNotConfigured("Fish Audio rejected the API key (401)") from exc
            if exc.code == 402:
                raise ProviderError("Fish Audio: no credits left on this plan (402)") from exc
            raise ProviderError(f"Fish Audio http {exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise ProviderError(f"Fish Audio unreachable: {exc}") from exc
