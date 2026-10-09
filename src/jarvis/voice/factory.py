"""Builds the voice stack from config. Imported lazily so text-only use never loads audio libraries."""

from __future__ import annotations

from typing import TYPE_CHECKING

from jarvis.config import Config
from jarvis.errors import ConfigError
from jarvis.providers.stt.base import SpeechToTextProvider
from jarvis.providers.tts.base import TextToSpeechProvider

if TYPE_CHECKING:
    from jarvis.app import Runtime
    from jarvis.voice.assistant import VoiceAssistant


def create_tts(config: Config) -> TextToSpeechProvider | None:
    cfg = config.get("voice.tts", {}) or {}
    provider = str(cfg.get("provider", "fish_audio"))
    if provider in ("none", ""):
        return None
    if provider != "fish_audio":
        raise ConfigError(f"unknown voice.tts.provider: {provider}")
    from jarvis.providers.tts.cache import CachedTTS
    from jarvis.providers.tts.fish_audio import FishAudioTTS

    fish = FishAudioTTS(
        config.secrets.get("FISH_API_KEY"), str(cfg.get("voice_id") or "") or None,
        model=str(cfg.get("model", "s2.1-pro-free")), sample_rate=int(cfg.get("sample_rate", 24000)),
        speed=float(cfg.get("speed", 1.0)), latency=str(cfg.get("latency", "balanced")),
        timeout_seconds=float(cfg.get("timeout_seconds", 30)),
    )
    settings = f"{fish.model}|{fish.voice_id}|{fish.speed}|{fish.latency}"
    return CachedTTS(fish, config.data_dir / "cache" / "tts", int(cfg.get("cache_mb", 200)), settings)


def create_stt(config: Config) -> SpeechToTextProvider:
    cfg = config.get("voice.stt", {}) or {}
    provider = str(cfg.get("provider", "whisper_local"))
    if provider != "whisper_local":
        raise ConfigError(f"unknown voice.stt.provider: {provider}")
    from jarvis.providers.stt.whisper_local import WhisperLocalSTT

    model_dir = cfg.get("model_dir")
    return WhisperLocalSTT(
        str(cfg.get("model", "small")), (config.root / str(model_dir)).resolve() if model_dir else None,
        device=str(cfg.get("device", "cpu")), compute_type=str(cfg.get("compute_type", "int8")),
        beam_size=int(cfg.get("beam_size", 1)), language=str(cfg.get("language", config.language)),
    )


def build_voice(rt: Runtime) -> VoiceAssistant:
    from jarvis.voice.assistant import VoiceAssistant
    from jarvis.voice.audio import Player, Recorder

    config = rt.config
    stt = create_stt(config)
    tts = create_tts(config)
    audio = config.get("voice.audio", {}) or {}
    recorder = Recorder(stt.sample_rate, audio.get("input_device"))
    rate = tts.sample_rate if tts else 24000
    return VoiceAssistant(
        rt.agent, rt.bus, stt, tts, recorder,
        sink_factory=lambda: Player(rate, audio.get("output_device")),
        language=str((config.get("voice.stt", {}) or {}).get("language", config.language)),
    )
