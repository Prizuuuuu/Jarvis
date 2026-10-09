"""Telegram: important notifications to the phone, and talking to JARVIS from it (text or voice notes).

Free (Telegram Bot API). Setup: create a bot with @BotFather, put TELEGRAM_BOT_TOKEN in .env, then
run `jarvis telegram pair` and send the shown code to the bot from your phone. Only that paired chat
is ever answered; every other chat is ignored and logged.

Data leaving the PC: the messages exchanged with that chat go through Telegram's servers (not
end-to-end encrypted). See docs/architecture/security.md.
"""

from __future__ import annotations

import contextlib
import io
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from jarvis.errors import ProviderError
from jarvis.proactive.policy import PRIORITIES

if TYPE_CHECKING:
    from jarvis.ui.controller import JarvisApp

logger = logging.getLogger("jarvis.telegram")

API = "https://api.telegram.org"
MAX_MESSAGE = 4000


class TelegramClient:
    def __init__(self, token: str, opener: Callable[..., Any] | None = None) -> None:
        self._token = token
        self._open = opener or urllib.request.urlopen

    def call(self, method: str, params: dict[str, Any] | None = None, *, http_timeout: float = 30) -> Any:
        # API parameters travel in a dict: Telegram has its own `timeout` parameter (long polling),
        # which must not collide with the HTTP timeout of this request.
        req = urllib.request.Request(
            f"{API}/bot{self._token}/{method}", data=json.dumps(params or {}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with self._open(req, timeout=http_timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # Never include the URL (it contains the token) in errors.
            raise ProviderError(f"telegram {method}: http {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise ProviderError(f"telegram {method}: {type(exc).__name__}") from exc
        if not data.get("ok"):
            raise ProviderError(f"telegram {method}: {data.get('description', 'error')}")
        return data.get("result")

    def send_message(self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None) -> None:
        for start in range(0, max(1, len(text)), MAX_MESSAGE):
            params: dict[str, Any] = {"chat_id": chat_id, "text": text[start:start + MAX_MESSAGE]}
            if reply_markup and start + MAX_MESSAGE >= len(text):
                params["reply_markup"] = reply_markup
            self.call("sendMessage", params)

    def get_updates(self, offset: int | None, timeout: int = 25) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            params["offset"] = offset
        return list(self.call("getUpdates", params, http_timeout=timeout + 10) or [])

    def download_file(self, file_id: str) -> bytes:
        info = self.call("getFile", {"file_id": file_id})
        req = urllib.request.Request(f"{API}/file/bot{self._token}/{info['file_path']}")
        with self._open(req, timeout=30) as resp:
            return bytes(resp.read())

    def send_voice(self, chat_id: int, ogg: bytes) -> None:
        boundary = uuid.uuid4().hex
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"voice\"; filename=\"jarvis.ogg\"\r\n"
            "Content-Type: audio/ogg\r\n\r\n"
        ).encode() + ogg + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(f"{API}/bot{self._token}/sendVoice", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        with self._open(req, timeout=60) as resp:
            resp.read()


def decode_voice_note(ogg: bytes, rate: int = 16000) -> bytes:
    """Telegram voice notes (OGG/Opus) → 16-bit mono PCM, using PyAV (installed with faster-whisper)."""
    import av

    pcm = bytearray()
    with av.open(io.BytesIO(ogg), mode="r") as container:
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                pcm += out.to_ndarray().tobytes()
        for out in resampler.resample(None):
            pcm += out.to_ndarray().tobytes()
    return bytes(pcm)


def encode_voice_note(pcm: bytes, rate: int) -> bytes:
    """16-bit mono PCM → OGG/Opus for sendVoice."""
    import av
    import numpy as np

    buf = io.BytesIO()
    with av.open(buf, mode="w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=48000)
        stream.layout = "mono"
        resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
        samples = np.frombuffer(pcm, dtype=np.int16).reshape(1, -1)
        frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = rate
        for resampled in resampler.resample(frame) + resampler.resample(None):
            for packet in stream.encode(resampled):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return buf.getvalue()


def pair(client: TelegramClient, wait_seconds: int = 300, on_code: Callable[[str], None] | None = None) -> int | None:
    """Show a one-time code; the chat that sends it becomes the only authorised chat."""
    code = f"{secrets.randbelow(900000) + 100000}"
    if on_code:
        on_code(code)
    offset = None
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        for update in client.get_updates(offset, timeout=20):
            offset = update["update_id"] + 1
            message = update.get("message") or {}
            if str(message.get("text", "")).strip() == code:
                chat_id = int(message["chat"]["id"])
                client.send_message(chat_id, "✅ Vinculado. A partir de ahora solo este chat puede hablar con JARVIS.")
                client.get_updates(offset, timeout=0)  # acknowledge
                return chat_id
    return None


class TelegramService:
    def __init__(self, app: JarvisApp, client: TelegramClient, chat_id: int, *,
                 min_priority: str = "high", voice_replies: bool = False) -> None:
        self.app = app
        self.client = client
        self.chat_id = int(chat_id)
        self.min_priority = PRIORITIES.get(min_priority, 2)
        self.voice_replies = voice_replies
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._turn_active = threading.Event()
        self._events = app.hub.subscribe()

    def start(self) -> None:
        self.app.extra_notifiers.append(self.notify)
        self._thread = threading.Thread(target=self._run, name="jarvis-telegram", daemon=True)
        self._thread.start()
        threading.Thread(target=self._watch_confirmations, name="jarvis-telegram-confirm", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self.app.hub.unsubscribe(self._events)

    def notify(self, title: str, body: str, priority: str) -> None:
        if PRIORITIES.get(priority, 1) >= self.min_priority:
            try:
                self.client.send_message(self.chat_id, f"🔔 {title}\n{body}")
            except ProviderError as exc:
                logger.warning("telegram notify failed", extra={"fields": {"error": exc.detail}})

    def _watch_confirmations(self) -> None:
        """Mirror tool confirmations to the phone while a Telegram turn is running."""
        import queue as _q

        while not self._stop.is_set():
            try:
                event = self._events.get(timeout=1)
            except _q.Empty:
                continue
            if event.get("type") == "confirm" and self._turn_active.is_set():
                keyboard = {"inline_keyboard": [[
                    {"text": "✅ Confirmar", "callback_data": f"confirm:{event['id']}:yes"},
                    {"text": "✖ Cancelar", "callback_data": f"confirm:{event['id']}:no"},
                ]]}
                with contextlib.suppress(ProviderError):
                    self.client.send_message(self.chat_id, f"¿Confirmas?\n{event['summary']}", keyboard)

    def _run(self) -> None:
        offset: int | None = None
        backoff = 2.0
        while not self._stop.is_set():
            try:
                updates = self.client.get_updates(offset, timeout=25)
                backoff = 2.0
            except ProviderError as exc:
                logger.info("telegram poll failed", extra={"fields": {"error": exc.detail}})
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 120)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    self._handle(update)
                except Exception:
                    logger.exception("telegram update failed")

    def _authorised(self, chat: dict[str, Any]) -> bool:
        ok = int(chat.get("id", 0)) == self.chat_id
        if not ok:
            logger.warning("telegram message from unknown chat ignored", extra={"fields": {"chat": chat.get("id")}})
        return ok

    def _handle(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            cq = update["callback_query"]
            if not self._authorised((cq.get("message") or {}).get("chat") or {}):
                return
            _, confirm_id, answer = [*str(cq.get("data", "")).split(":"), "", "", ""][:3]
            ok = self.app.resolve_confirmation(confirm_id, answer == "yes")
            self.client.call("answerCallbackQuery",
                             {"callback_query_id": cq["id"], "text": "Hecho" if ok else "Ya no está pendiente"})
            return
        message = update.get("message") or {}
        if not message or not self._authorised(message.get("chat") or {}):
            return
        text = str(message.get("text") or "").strip()
        is_voice = "voice" in message
        if is_voice:
            va = self.app.voice()
            if va is None:
                self.client.send_message(self.chat_id, "No puedo procesar audio ahora mismo.")
                return
            pcm = decode_voice_note(self.client.download_file(message["voice"]["file_id"]), va.stt.sample_rate)
            text = va.stt.transcribe(pcm)
            if not text:
                self.client.send_message(self.chat_id, "No entendí el audio.")
                return
        if not text or text.startswith("/start"):
            self.client.send_message(self.chat_id, "Hola. Escríbeme o mándame una nota de voz.")
            return
        self.client.call("sendChatAction", {"chat_id": self.chat_id, "action": "typing"})
        self._turn_active.set()
        try:
            reply = self.app.ask_sync(text, channel="telegram")
        finally:
            self._turn_active.clear()
        prefix = f"🎙 «{text}»\n\n" if is_voice else ""
        self.client.send_message(self.chat_id, prefix + reply)
        if self.voice_replies and is_voice:
            self._send_voice_reply(reply)

    def _send_voice_reply(self, text: str) -> None:
        va = self.app.voice()
        if va is None or va.tts is None:
            return
        try:
            from jarvis.voice.speech import speakable

            pcm = b"".join(va.tts.synthesize(speakable(text)))
            self.client.send_voice(self.chat_id, encode_voice_note(pcm, va.tts.sample_rate))
        except Exception as exc:
            logger.warning("telegram voice reply failed", extra={"fields": {"error": type(exc).__name__}})
