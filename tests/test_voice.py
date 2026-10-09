"""Voice stack tests: no network, no audio hardware, no real models."""

import io
import json
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from jarvis.app import build_runtime
from jarvis.config import Config
from jarvis.errors import ProviderError, ProviderNotConfigured
from jarvis.providers.llm.base import LLMResponse, Message, StopReason, ToolCall
from jarvis.providers.llm.ollama_provider import OllamaProvider
from jarvis.providers.llm.scripted import ScriptedProvider
from jarvis.providers.stt.whisper_local import WhisperLocalSTT
from jarvis.providers.tts.cache import CachedTTS
from jarvis.providers.tts.fish_audio import API_URL, FishAudioTTS
from jarvis.voice.assistant import VoiceAssistant
from jarvis.voice.audio import resample
from jarvis.voice.speech import SentenceSplitter, Speaker, speakable

# --- fakes --------------------------------------------------------------------------------------


class FakeTTS:
    name = "fake"
    sample_rate = 24000

    def __init__(self, delay: float = 0.0) -> None:
        self.calls: list[str] = []
        self.delay = delay

    def synthesize(self, text: str, should_stop: Callable[[], bool] | None = None) -> Iterator[bytes]:
        self.calls.append(text)
        for _ in range(3):
            if should_stop and should_stop():
                return
            time.sleep(self.delay)
            yield b"\x01\x00" * 10

    def health(self) -> tuple[bool, str]:
        return True, "fake"


class FakeSink:
    def __init__(self) -> None:
        self.data = bytearray()
        self.stopped = 0

    def write(self, pcm: bytes) -> None:
        self.data += pcm

    def wait(self, timeout: float | None = None) -> bool:
        return True

    def stop(self) -> None:
        self.stopped += 1


class FakeRecorder:
    def __init__(self, pcm: bytes = b"\x00\x01" * 16000) -> None:
        self.pcm = pcm
        self.started = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> bytes:
        return self.pcm

    def record_until_silence(self, **_: Any) -> bytes:
        return self.pcm


class FakeSTT:
    name = "fake"
    sample_rate = 16000

    def __init__(self, text: str = "¿qué hora es?") -> None:
        self.text = text

    def transcribe(self, pcm: bytes, language: str | None = None) -> str:
        return self.text

    def health(self) -> tuple[bool, str]:
        return True, "fake"

    def warmup(self) -> None:
        pass


# --- text shaping -------------------------------------------------------------------------------

def test_speakable_strips_markdown_and_emoji() -> None:
    raw = "### Hoy\n- [ ] **Pagar** la luz ❌ — ver [[Tareas|mis tareas]] y [web](http://x.y) `code`"
    assert speakable(raw) == "Hoy\nPagar la luz, ver mis tareas y web code"


def test_sentence_splitter_streams_complete_sentences() -> None:
    s = SentenceSplitter(min_chars=10)
    out: list[str] = []
    tokens = ["Hola.", "Esto", "es", "una", "prueba", "larga.", "Y", "otra", "frase", "más?", "Final", "sin", "punto"]
    for token in tokens:
        out += s.feed(token + " ")
    assert out == ["Hola. Esto es una prueba larga.", "Y otra frase más?"]
    assert s.flush() == ["Final sin punto"]


def test_resample_length() -> None:
    pcm = b"\x00\x10" * 24000
    assert len(resample(pcm, 24000, 16000)) == 16000 * 2
    assert resample(pcm, 16000, 16000) is pcm


# --- Fish Audio ---------------------------------------------------------------------------------

class FakeResponse(io.BytesIO):
    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *a: Any) -> None:
        self.close()


def test_fish_request_shape_and_sample_alignment() -> None:
    seen: dict[str, Any] = {}

    def opener(req: Any, timeout: float) -> FakeResponse:
        seen["url"], seen["headers"], seen["body"] = req.full_url, dict(req.header_items()), json.loads(req.data)
        return FakeResponse(b"\x01" * 4097)  # odd length: last byte must not be emitted

    tts = FishAudioTTS("k-secret", "voice123", sample_rate=24000, speed=1.1, opener=opener)
    chunks = list(tts.synthesize("Hola"))
    assert sum(len(c) for c in chunks) == 4096 and all(len(c) % 2 == 0 for c in chunks)
    assert seen["url"] == API_URL
    assert seen["headers"]["Authorization"] == "Bearer k-secret"
    assert seen["headers"]["Model"] == "s2.1-pro-free"
    assert seen["body"] == {"text": "Hola", "format": "pcm", "sample_rate": 24000, "latency": "balanced",
                            "normalize": True, "prosody": {"speed": 1.1}, "reference_id": "voice123"}


@pytest.mark.parametrize(("code", "exc"), [(401, ProviderNotConfigured), (402, ProviderError), (500, ProviderError)])
def test_fish_http_errors(code: int, exc: type) -> None:
    def opener(req: Any, timeout: float) -> Any:
        raise urllib.error.HTTPError(API_URL, code, "x", {}, io.BytesIO(b"err"))  # type: ignore[arg-type]

    with pytest.raises(exc):
        list(FishAudioTTS("k", None, opener=opener).synthesize("x"))


def test_fish_without_key() -> None:
    tts = FishAudioTTS(None, None)
    assert tts.health()[0] is False
    with pytest.raises(ProviderNotConfigured):
        list(tts.synthesize("x"))


def test_fish_key_not_in_repr_or_health() -> None:
    tts = FishAudioTTS("super-secret-key", "v")
    assert "super-secret-key" not in repr(vars(tts).get("voice_id")) + tts.health()[1]


# --- cache --------------------------------------------------------------------------------------

def test_tts_cache_hit_and_eviction(tmp_path: Path) -> None:
    inner = FakeTTS()
    cache = CachedTTS(inner, tmp_path, max_mb=1, settings="v1")
    first = b"".join(cache.synthesize("hola"))
    second = b"".join(cache.synthesize("hola"))
    assert first == second and inner.calls == ["hola"]
    (tmp_path / "big.pcm").write_bytes(b"\x00" * (2 * 1024 * 1024))
    assert cache.evict() >= 1


def test_tts_cache_skips_interrupted_audio(tmp_path: Path) -> None:
    cache = CachedTTS(FakeTTS(), tmp_path)
    stop = threading.Event()
    gen = cache.synthesize("hola", should_stop=stop.is_set)
    next(gen)
    stop.set()
    list(gen)
    assert list(tmp_path.glob("*.pcm")) == []


# --- speaker pipeline ---------------------------------------------------------------------------

def test_speaker_speaks_every_sentence_in_order() -> None:
    tts, sink = FakeTTS(), FakeSink()
    sp = Speaker(tts, sink)
    for token in ["Primera", "frase", "bastante", "larga.", "Segunda", "frase", "también", "larga!", "Fin"]:
        sp.feed(token + " ")
    sp.finish()
    sp.wait(5)
    assert tts.calls == ["Primera frase bastante larga.", "Segunda frase también larga!", "Fin"]
    assert len(sink.data) == 3 * 3 * 20 and sp.first_audio_ms is not None


def test_speaker_stop_drops_pending_audio() -> None:
    tts, sink = FakeTTS(delay=0.05), FakeSink()
    sp = Speaker(tts, sink)
    sp.feed("Una frase larga para hablar. Otra frase larga para hablar. Y una tercera muy larga. ")
    time.sleep(0.07)
    sp.stop()
    sp.wait(5)
    assert len(tts.calls) <= 2 and sink.stopped == 1


# --- assistant + agent cancellation -------------------------------------------------------------

def voice(config: Config, script: list[Any], tts: Any = None) -> VoiceAssistant:
    rt = build_runtime(config, llm=ScriptedProvider(script))
    return VoiceAssistant(rt.agent, rt.bus, FakeSTT(), tts or FakeTTS(), FakeRecorder(), FakeSink)


def test_voice_turn_end_to_end(config: Config) -> None:
    va = voice(config, [LLMResponse("Son las tres de la tarde. Nada urgente.", [], StopReason.END, "s")])
    va.start_listening()
    text, _ = va.stop_listening()
    turn = va.respond(text)
    assert turn.reply is not None and turn.reply.text.startswith("Son las tres")
    assert turn.ttfa_ms is not None and turn.tts_error is None
    assert "modo voz" in va.agent.session.messages[0].text
    assert va.agent.session.state.value == "idle"


def test_interrupt_cancels_generation_and_keeps_history_valid(config: Config) -> None:
    def slow(messages: list[Message]) -> LLMResponse:
        return LLMResponse("palabra " * 400, [], StopReason.END, "s")

    va = voice(config, [slow], tts=FakeTTS(delay=0.01))
    holder: dict[str, Any] = {}
    seen = threading.Event()

    def on_text(delta: str) -> None:
        seen.set()
        time.sleep(0.001)

    worker = threading.Thread(target=lambda: holder.setdefault("t", va.respond("habla", on_text=on_text)))
    worker.start()
    seen.wait(5)
    va.interrupt()
    worker.join(5)
    reply = holder["t"].reply
    assert reply.cancelled and reply.text.endswith("[…]")
    roles = [m.role for m in va.agent.session.messages]
    assert roles == ["user", "assistant"]


def test_cancel_during_tool_round_closes_tool_calls(config: Config) -> None:
    rt = build_runtime(config, llm=ScriptedProvider([
        LLMResponse("", [ToolCall("c1", "get_current_time", {})], StopReason.TOOL_USE, "s")]))
    cancel = threading.Event()
    orig = rt.executor.execute

    def execute_then_cancel(name: str, raw: dict[str, Any]) -> Any:
        result = orig(name, raw)
        cancel.set()
        return result

    rt.agent.executor.execute = execute_then_cancel  # type: ignore[method-assign]
    reply = rt.agent.run("hora", cancel=cancel)
    assert reply.cancelled
    assert [m.role for m in rt.session.messages] == ["user", "assistant", "user", "assistant"]


# --- streaming LLM ------------------------------------------------------------------------------

def test_ollama_streaming_collects_text_and_tool_calls() -> None:
    class Streaming(OllamaProvider):
        def _stream(self, path: str, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
            assert payload["stream"] is True
            yield {"message": {"content": "Hola "}}
            yield {"message": {"content": "mundo", "tool_calls": [
                {"function": {"name": "get_current_time", "arguments": {}}}]}}
            yield {"done": True, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 2, "model": "m"}

    deltas: list[str] = []
    p = Streaming("http://127.0.0.1:11434", {"default": {"model": "m"}})
    out = p.complete(system="s", messages=[Message("user", text="x")], tools=[], on_text=deltas.append)
    assert deltas == ["Hola ", "mundo"] and out.text == "Hola mundo"
    assert out.stop is StopReason.TOOL_USE and out.tool_calls[0].name == "get_current_time"
    assert out.usage.output_tokens == 2


def test_whisper_ignores_tiny_audio_without_loading_model() -> None:
    stt = WhisperLocalSTT()
    assert stt.transcribe(b"\x00\x00" * 100) == ""
    assert stt._model is None
