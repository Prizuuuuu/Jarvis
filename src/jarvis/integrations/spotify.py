"""Spotify Web API (Premium): play by name, pause/resume/skip/volume, what's playing.

Setup: create an app at developer.spotify.com (owner must have Premium since 2026), add the redirect
URI http://127.0.0.1:8888/callback, put SPOTIFY_CLIENT_ID in .env, then `jarvis spotify auth`.
PKCE flow: no client secret. Tokens live in the Windows Credential Manager.
"""

from __future__ import annotations

import threading
import time
import urllib.parse
from typing import Any

from jarvis.errors import ProviderError, ProviderNotConfigured
from jarvis.integrations.http import HttpStatusError, Opener, request_json
from jarvis.integrations.oauth import run_loopback_flow
from jarvis.security.credentials import TokenStore

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"  # noqa: S105 - endpoint, not a secret
API = "https://api.spotify.com/v1"
SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
          "playlist-read-private playlist-read-collaborative")
TOKEN_NAME = "spotify"  # noqa: S105 - key name
KINDS = {"track": "tracks", "playlist": "playlists", "album": "albums", "artist": "artists"}


class SpotifyService:
    def __init__(self, client_id: str | None, store: TokenStore, *, redirect_port: int = 8888,
                 opener: Opener | None = None) -> None:
        self.client_id = client_id or ""
        self.store = store
        self.redirect_port = redirect_port
        self._opener = opener
        self._lock = threading.Lock()
        self._access: tuple[str, float] | None = None

    @property
    def has_client(self) -> bool:
        return bool(self.client_id)

    @property
    def configured(self) -> bool:
        return self.has_client and self.store.load(TOKEN_NAME) is not None

    # --- auth ---------------------------------------------------------------------------------

    def authorize(self, open_browser: Any = None) -> None:
        if not self.has_client:
            raise ProviderNotConfigured("missing SPOTIFY_CLIENT_ID")

        def auth_url(redirect: str, state: str, challenge: str) -> str:
            return AUTH_URL + "?" + urllib.parse.urlencode({
                "client_id": self.client_id, "response_type": "code", "redirect_uri": redirect, "scope": SCOPES,
                "state": state, "code_challenge_method": "S256", "code_challenge": challenge,
            })

        kwargs = {"open_browser": open_browser} if open_browser else {}
        code, redirect, pkce = run_loopback_flow(auth_url, port=self.redirect_port, **kwargs)
        tokens = request_json("POST", TOKEN_URL, service="spotify", opener=self._opener, form={
            "client_id": self.client_id, "grant_type": "authorization_code", "code": code,
            "redirect_uri": redirect, "code_verifier": pkce.verifier,
        })
        self._store_tokens(tokens)

    def _store_tokens(self, tokens: dict[str, Any]) -> None:
        saved = self.store.load(TOKEN_NAME) or {}
        refresh = tokens.get("refresh_token") or saved.get("refresh_token")  # Spotify may rotate it
        if not refresh:
            raise ProviderNotConfigured("Spotify did not return a refresh token")
        self.store.save(TOKEN_NAME, {"refresh_token": refresh})
        self._access = (tokens["access_token"], time.time() + int(tokens.get("expires_in", 3600)) - 60)

    def _token(self) -> str:
        with self._lock:
            if self._access and time.time() < self._access[1]:
                return self._access[0]
            saved = self.store.load(TOKEN_NAME)
            if not saved:
                raise ProviderNotConfigured("Spotify not authorized: run `jarvis spotify auth`")
            tokens = request_json("POST", TOKEN_URL, service="spotify", opener=self._opener, form={
                "client_id": self.client_id, "grant_type": "refresh_token", "refresh_token": saved["refresh_token"],
            })
            self._store_tokens(tokens)
            assert self._access is not None
            return self._access[0]

    def _api(self, method: str, path: str, **kwargs: Any) -> Any:
        return request_json(method, API + path, service="spotify", token=self._token(), opener=self._opener,
                            **kwargs)

    # --- playback -----------------------------------------------------------------------------

    def now_playing(self) -> dict[str, Any] | None:
        data = self._api("GET", "/me/player")
        item = data.get("item") if isinstance(data, dict) else None
        if not item:
            return None
        artists = ", ".join(a.get("name", "") for a in item.get("artists", []))
        return {"title": item.get("name", ""), "artist": artists, "album": (item.get("album") or {}).get("name", ""),
                "playing": bool(data.get("is_playing")), "device": (data.get("device") or {}).get("name", ""),
                "volume": (data.get("device") or {}).get("volume_percent")}

    def _device_id(self) -> str | None:
        """An active device, or the first available one (playback needs a running Spotify client)."""
        devices = self._api("GET", "/me/player/devices").get("devices", [])
        if not devices:
            raise ProviderError("no Spotify device: open Spotify on the PC or phone first")
        active = next((d for d in devices if d.get("is_active")), None)
        return None if active else str(devices[0].get("id"))

    def play(self, query: str, kind: str = "track") -> str:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}")
        found = self._api("GET", "/search", params={"q": query, "type": kind, "limit": 5})
        items = [i for i in (found.get(KINDS[kind]) or {}).get("items", []) if i]
        if not items:
            return f"No encontré «{query}» en Spotify."
        item = items[0]
        device = self._device_id()
        params = {"device_id": device} if device else None
        body = {"uris": [item["uri"]]} if kind == "track" else {"context_uri": item["uri"]}
        self._api("PUT", "/me/player/play", params=params, body=body)
        by = ", ".join(a.get("name", "") for a in item.get("artists", [])) if kind in ("track", "album") else ""
        return f"Reproduciendo {item.get('name', '')}" + (f" de {by}" if by else "")

    def control(self, action: str, value: int | None = None) -> str:
        try:
            if action == "pause":
                self._api("PUT", "/me/player/pause")
            elif action == "resume":
                device = self._device_id()
                self._api("PUT", "/me/player/play", params={"device_id": device} if device else None)
            elif action == "next":
                self._api("POST", "/me/player/next")
            elif action == "previous":
                self._api("POST", "/me/player/previous")
            elif action == "volume":
                level = max(0, min(100, int(value if value is not None else 50)))
                self._api("PUT", "/me/player/volume", params={"volume_percent": level})
            elif action == "shuffle_on":
                self._api("PUT", "/me/player/shuffle", params={"state": "true"})
            elif action == "shuffle_off":
                self._api("PUT", "/me/player/shuffle", params={"state": "false"})
            else:
                raise ValueError(f"unknown action {action}")
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError("no active Spotify device: open Spotify first") from exc
            if exc.status == 403:
                raise ProviderError("Spotify refused the command (Premium required)") from exc
            raise
        return "ok"
