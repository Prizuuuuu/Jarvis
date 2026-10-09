"""Voice commands for the CLI: `jarvis voice`, `jarvis say`, `jarvis debug voice`."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from typing import Any

from jarvis.app import Runtime
from jarvis.errors import JarvisError
from jarvis.i18n import t

logger = logging.getLogger("jarvis.cli")


def _key_pressed() -> str | None:
    """Non-blocking single key read (Windows console). Returns None when nothing was pressed."""
    if sys.platform != "win32":
        return None
    import msvcrt

    if msvcrt.kbhit():
        return str(msvcrt.getwch())
    return None


def _drain_keys() -> None:
    while _key_pressed() is not None:
        pass


def run_voice(rt: Runtime, hands_free: bool) -> int:
    from jarvis.voice.factory import build_voice

    lang = rt.config.language
    va = build_voice(rt)
    tts_ok, tts_detail = va.tts.health() if va.tts else (False, "desactivado")
    if not tts_ok:
        print(f"⚠ {t('voice.no_tts', lang)} ({tts_detail})")
    print(t("voice.loading", lang))
    va.stt.warmup()
    print(t("voice.banner_hands_free" if hands_free else "voice.banner", lang))
    try:
        while True:
            try:
                if hands_free:
                    print(t("voice.listening", lang), flush=True)
                    text, stt_ms = va.listen_hands_free(
                        silence_seconds=float(rt.config.get("voice.audio.silence_seconds", 1.0)),
                        max_seconds=float(rt.config.get("voice.audio.max_record_seconds", 30)),
                    )
                else:
                    cmd = input(t("voice.press_to_talk", lang)).strip().lower()
                    if cmd in ("q", "salir", "exit", "quit"):
                        return 0
                    va.start_listening()
                    input(t("voice.press_to_stop", lang))
                    text, stt_ms = va.stop_listening()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if not text:
                print(t("voice.nothing_heard", lang))
                continue
            print(f"{'Tú' if lang == 'es' else 'You'}: {text}   ({stt_ms:.0f} ms)")
            if text.strip(" .¡!").lower() in ("salir", "adiós", "adios", "exit", "goodbye"):
                va.say(t("voice.goodbye", lang))
                return 0
            _respond_interruptible(rt, va, text)
    finally:
        va.close()


def _respond_interruptible(rt: Runtime, va: Any, text: str) -> None:
    lang = rt.config.language
    name = rt.config.get("assistant.name", "JARVIS")
    result: dict[str, Any] = {}

    def work() -> None:
        try:
            result["turn"] = va.respond(text, on_text=lambda d: print(d, end="", flush=True))
        except Exception as exc:  # surfaced below, never as a stack trace
            result["error"] = exc

    print(f"{name}: ", end="", flush=True)
    _drain_keys()
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    while worker.is_alive():
        if _key_pressed() is not None:  # any key = barge-in
            va.interrupt()
            print(f"\n{t('voice.interrupted', lang)}")
        worker.join(0.05)
    print()
    if "error" in result:
        exc = result["error"]
        code = exc.code if isinstance(exc, JarvisError) else "error.unexpected"
        logger.warning("voice turn failed", extra={"fields": {"error": type(exc).__name__}})
        print(t(code, lang, what=f"LLM ({rt.llm.name})", missing=getattr(exc, "detail", "")))
        return
    turn = result.get("turn")
    if turn is not None and turn.tts_error:
        print(f"⚠ {t('voice.tts_failed', lang)} ({turn.tts_error})")
    if rt.config.get("logging.debug") and turn is not None:
        print(f"  ttfa={turn.ttfa_ms} ms  metrics={rt.metrics.summary()}")


def cmd_say(rt: Runtime, text: str) -> int:
    from jarvis.voice.factory import build_voice

    va = build_voice(rt)
    try:
        ttfa = va.say(text)
    except JarvisError as exc:
        print(t(exc.code, rt.config.language, what="TTS", missing=exc.detail))
        return 1
    finally:
        va.close()
    if ttfa is None:
        print(t("voice.no_tts", rt.config.language))
        return 1
    print(f"ok (primer audio en {ttfa:.0f} ms)")
    return 0


def cmd_debug_voice(rt: Runtime, args: argparse.Namespace) -> int:
    import sounddevice as sd

    from jarvis.voice.audio import Recorder
    from jarvis.voice.factory import create_stt, create_tts

    cfg = rt.config.get("voice.audio", {}) or {}
    print("Dispositivos predeterminados:")
    print(f"  entrada: {sd.query_devices(kind='input')['name']}")
    print(f"  salida : {sd.query_devices(kind='output')['name']}")
    stt = create_stt(rt.config)
    tts = create_tts(rt.config)
    print(f"STT: {stt.health()}")
    print(f"TTS: {tts.health() if tts else 'desactivado'}")

    seconds = 4
    print(f"\nHabla durante {seconds} s para probar el micrófono…")
    rec = Recorder(stt.sample_rate, cfg.get("input_device"))
    rec.start()
    peak = 0.0
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        peak = max(peak, rec.level)
        bar = "█" * min(40, int(rec.level / 250))
        print(f"\r  nivel {bar:<40}", end="", flush=True)
        time.sleep(0.05)
    pcm = rec.stop()
    print(f"\n  pico de nivel: {peak:.0f} {'(bajo: revisa el micrófono)' if peak < 500 else '(ok)'}")
    start = time.perf_counter()
    stt.warmup()
    load_ms = (time.perf_counter() - start) * 1000
    start = time.perf_counter()
    text = stt.transcribe(pcm)
    print(f"  transcripción ({(time.perf_counter() - start) * 1000:.0f} ms, carga {load_ms:.0f} ms): {text!r}")
    if tts and not args.text:
        return 0
    if tts:
        from jarvis.voice.audio import Player

        player = Player(tts.sample_rate, cfg.get("output_device"))
        start = time.perf_counter()
        first = None
        for chunk in tts.synthesize(" ".join(args.text)):
            first = first or (time.perf_counter() - start) * 1000
            player.write(chunk)
        player.wait(30)
        player.close()
        print(f"  TTS primer audio: {first:.0f} ms" if first else "  TTS sin audio")
    return 0
