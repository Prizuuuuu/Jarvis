"""OAuth 2.0 authorization-code flow with PKCE and a loopback redirect, for desktop apps.

Used by Google Calendar and Spotify. The browser goes to the provider, the provider redirects to
http://127.0.0.1:<port>/callback, a one-shot local server captures the code (state-checked) and the
code is exchanged for tokens. Nothing is exposed beyond loopback and the server stops right after.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
import urllib.parse
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from jarvis.errors import ProviderError

PAGE_OK = ("<html><body style='font-family:sans-serif;background:#05090e;color:#cfe9f5;padding:40px'>"
           "<h2>JARVIS conectado ✓</h2><p>Ya puedes cerrar esta pestaña.</p></body></html>")
PAGE_ERR = ("<html><body style='font-family:sans-serif;background:#05090e;color:#ff9b9b;padding:40px'>"
            "<h2>No se pudo conectar</h2><p>Vuelve a la terminal para ver el motivo.</p></body></html>")


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str

    @classmethod
    def create(cls) -> Pkce:
        verifier = secrets.token_urlsafe(64)[:96]
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return cls(verifier, challenge)


class _Callback:
    def __init__(self, state: str) -> None:
        self.state = state
        self.code: str | None = None
        self.error: str | None = None
        self.done = threading.Event()


def _handler(cb: _Callback, path: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # never print the code
            pass

        def do_GET(self) -> None:
            url = urllib.parse.urlparse(self.path)
            if url.path != path:
                self.send_response(404)
                self.end_headers()
                return
            q = urllib.parse.parse_qs(url.query)
            if (q.get("state") or [""])[0] != cb.state:
                cb.error = "state mismatch (possible CSRF)"
            elif "error" in q:
                cb.error = q["error"][0]
            else:
                cb.code = (q.get("code") or [""])[0] or None
            ok = cb.code is not None and cb.error is None
            body = (PAGE_OK if ok else PAGE_ERR).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            cb.done.set()

    return Handler


def run_loopback_flow(
    build_auth_url: Callable[[str, str, str], str],
    *,
    port: int = 0,
    path: str = "/callback",
    timeout: float = 300,
    open_browser: Callable[[str], Any] = webbrowser.open,
) -> tuple[str, str, Pkce]:
    """Run the browser step. Returns (code, redirect_uri, pkce). `build_auth_url(redirect, state, challenge)`."""
    state = secrets.token_urlsafe(24)
    pkce = Pkce.create()
    cb = _Callback(state)
    server = HTTPServer(("127.0.0.1", port), _handler(cb, path))
    redirect = f"http://127.0.0.1:{server.server_address[1]}{path}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        open_browser(build_auth_url(redirect, state, pkce.challenge))
        end = time.monotonic() + timeout
        while not cb.done.wait(0.5):
            if time.monotonic() > end:
                raise ProviderError("authorization timed out")
    finally:
        server.shutdown()
        server.server_close()
    if cb.error or not cb.code:
        raise ProviderError(f"authorization failed: {cb.error or 'no code'}")
    return cb.code, redirect, pkce
