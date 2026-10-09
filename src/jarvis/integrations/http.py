"""Tiny JSON-over-HTTPS client for integrations (stdlib only). Never logs URLs, headers or bodies."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from jarvis.errors import ProviderError, ProviderNotConfigured

Opener = Callable[..., Any]


class HttpStatusError(ProviderError):
    def __init__(self, service: str, status: int, detail: str = "") -> None:
        super().__init__(f"{service}: http {status} {detail}".strip())
        self.status = status


def request_json(
    method: str,
    url: str,
    *,
    service: str,
    token: str | None = None,
    params: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    form: dict[str, str] | None = None,
    timeout: float = 20.0,
    opener: Opener | None = None,
) -> Any:
    if params:
        url = f"{url}?{urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})}"
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace") or "{}")
            err = payload.get("error")
            detail = str(err.get("message", "") if isinstance(err, dict)
                         else (err or payload.get("error_description", "")))
        except Exception:
            detail = ""
        if exc.code == 401:
            raise ProviderNotConfigured(f"{service}: unauthorized ({detail[:120]})") from exc
        raise HttpStatusError(service, exc.code, detail[:200]) from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise ProviderError(f"{service}: {type(exc).__name__}") from exc
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        return {}
