"""Local HTTP + Server-Sent-Events API for the desktop UI. stdlib only.

Security: binds to 127.0.0.1, every API call needs the per-launch random token, the Host header must
be loopback (blocks DNS-rebinding), and cross-origin POSTs are rejected. Static files come only from
the packaged `web/` folder.
"""

from __future__ import annotations

import hmac
import json
import logging
import mimetypes
import queue
import secrets
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, urlparse

from jarvis.ui.controller import JarvisApp

logger = logging.getLogger("jarvis.server")

MAX_BODY = 64 * 1024


class JarvisServer:
    def __init__(self, app: JarvisApp, host: str = "127.0.0.1", port: int = 0, token: str | None = None) -> None:
        if host not in ("127.0.0.1", "localhost"):
            raise ValueError("the UI server only binds to loopback")
        self.app = app
        self.token = token or secrets.token_urlsafe(24)
        handler = _make_handler(self)
        self.httpd = ThreadingHTTPServer((host, port), handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread: threading.Thread | None = None
        self.stopping = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def start(self) -> None:
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="jarvis-http", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.stopping.set()
        self.httpd.shutdown()
        self.httpd.server_close()


def _static(name: str) -> bytes | None:
    if "/" in name or "\\" in name or name.startswith("."):
        return None
    path = resources.files("jarvis.ui") / "web" / name
    return path.read_bytes() if path.is_file() else None


def _make_handler(server: JarvisServer) -> type[BaseHTTPRequestHandler]:
    app = server.app

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "JARVIS"

        def log_message(self, fmt: str, *args: Any) -> None:
            # Route to our logger (never stderr) and never log query strings: /api/events carries the token.
            logger.debug("http %s %s", self.command, urlparse(self.path).path)

        # --- guards ---------------------------------------------------------------------------

        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").split(":")[0]
            return host in ("127.0.0.1", "localhost")

        def _token_ok(self, query: dict[str, list[str]]) -> bool:
            given = self.headers.get("X-Jarvis-Token") or (query.get("t") or [""])[0]
            return hmac.compare_digest(given.encode(), server.token.encode())

        def _origin_ok(self) -> bool:
            origin = self.headers.get("Origin")
            return origin is None or origin == f"http://127.0.0.1:{server.port}" \
                or origin == f"http://localhost:{server.port}"

        def _send(self, status: int, body: bytes, ctype: str = "application/json; charset=utf-8",
                  extra: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: Any, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False, default=str).encode("utf-8"))

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ValueError("body too large")
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("body must be an object")
            return data

        # --- routes ---------------------------------------------------------------------------

        def do_GET(self) -> None:
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if not self._host_ok():
                return self._send(HTTPStatus.FORBIDDEN, b"{}")
            if url.path in ("/", "/index.html"):
                page = _static("index.html") or b""
                csp = ("default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob: mediastream:; "
                       "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'")
                return self._send(200, page, "text/html; charset=utf-8", {"Content-Security-Policy": csp})
            if url.path.startswith("/static/"):
                name = url.path.removeprefix("/static/")
                body = _static(name)
                if body is None:
                    return self._send(404, b"{}")
                ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
                return self._send(200, body, f"{ctype}; charset=utf-8" if ctype.startswith("text") or
                                  ctype.endswith("javascript") else ctype)
            if url.path == "/api/ping":
                return self._json({"ok": True})
            if not self._token_ok(query):
                return self._send(HTTPStatus.UNAUTHORIZED, b'{"error":"unauthorized"}')
            if url.path == "/api/events":
                return self._events()
            if url.path == "/api/state":
                return self._json(app.snapshot())
            if url.path == "/api/stats":
                return self._json(app.stats())
            if url.path == "/api/weather":
                try:
                    return self._json(app.weather.current())
                except Exception as exc:
                    logger.info("weather unavailable", extra={"fields": {"error": type(exc).__name__}})
                    return self._json({"configured": app.weather.configured, "error": "unavailable"})
            if url.path == "/api/export":
                body = app.export_markdown().encode("utf-8")
                return self._send(200, body, "text/markdown; charset=utf-8",
                                  {"Content-Disposition": 'attachment; filename="jarvis-conversacion.md"'})
            if url.path == "/api/health":
                from jarvis.cli import health_checks

                return self._json([{"status": s, "name": n, "detail": d} for s, n, d in
                                   health_checks(app.config, app.rt)])
            return self._send(404, b"{}")

        def do_POST(self) -> None:
            url = urlparse(self.path)
            if not (self._host_ok() and self._origin_ok() and self._token_ok({})):
                return self._send(HTTPStatus.FORBIDDEN, b'{"error":"forbidden"}')
            try:
                body = self._body()
            except (ValueError, json.JSONDecodeError):
                return self._send(HTTPStatus.BAD_REQUEST, b'{"error":"bad request"}')
            result = self._dispatch(url.path, body)
            if result is None:
                return self._send(404, b"{}")
            self._json(result)

        def _dispatch(self, path: str, body: dict[str, Any]) -> dict[str, Any] | None:
            if path == "/api/message":
                speak = body.get("speak")
                return {"accepted": app.send_message(str(body.get("text", ""))[:4000],
                                                     None if speak is None else bool(speak))}
            if path == "/api/voice/start":
                return {"listening": app.voice_start()}
            if path == "/api/voice/stop":
                app.voice_stop()
            elif path == "/api/interrupt":
                app.interrupt()
            elif path == "/api/confirm":
                return {"ok": app.resolve_confirmation(str(body.get("id")), bool(body.get("approved")))}
            elif path == "/api/clear":
                app.clear()
            elif path == "/api/settings":
                return self._settings(body)
            else:
                return None
            return {"ok": True}

        def _settings(self, body: dict[str, Any]) -> dict[str, Any]:
            for key in ("speak", "muted", "wakeword"):
                if key in body:
                    app.settings[key] = bool(body[key])
            app.hub.publish("settings", **app.settings)
            return app.settings

        def _events(self) -> None:
            q = app.hub.subscribe()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                self.wfile.write(b"retry: 2000\n\n")
                self.wfile.flush()
                while not server.stopping.is_set():
                    try:
                        event = q.get(timeout=15)
                        payload = json.dumps(event, ensure_ascii=False, default=str)
                        self.wfile.write(f"data: {payload}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                app.hub.unsubscribe(q)

    return Handler
