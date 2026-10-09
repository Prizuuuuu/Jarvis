"""OAuth tokens obtained at runtime (Google, Spotify) live in the OS credential store.

On Windows that is the Credential Manager (encrypted with the user's login via DPAPI), so refresh
tokens never sit in plain files, the vault, logs or git. Static secrets (API keys, app passwords)
stay in .env as before.
"""

from __future__ import annotations

import contextlib
import json
import logging
from typing import Any, Protocol

logger = logging.getLogger("jarvis.credentials")

SERVICE = "jarvis"


class TokenStore(Protocol):
    def load(self, name: str) -> dict[str, Any] | None: ...
    def save(self, name: str, data: dict[str, Any]) -> None: ...
    def delete(self, name: str) -> None: ...


class KeyringTokenStore:
    """OS credential store via `keyring`."""

    def load(self, name: str) -> dict[str, Any] | None:
        import keyring

        raw = keyring.get_password(SERVICE, name)
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def save(self, name: str, data: dict[str, Any]) -> None:
        import keyring

        keyring.set_password(SERVICE, name, json.dumps(data))

    def delete(self, name: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        with contextlib.suppress(PasswordDeleteError):
            keyring.delete_password(SERVICE, name)


class MemoryTokenStore:
    """In-memory store for tests."""

    def __init__(self) -> None:
        self.data: dict[str, dict[str, Any]] = {}

    def load(self, name: str) -> dict[str, Any] | None:
        return self.data.get(name)

    def save(self, name: str, data: dict[str, Any]) -> None:
        self.data[name] = dict(data)

    def delete(self, name: str) -> None:
        self.data.pop(name, None)


def default_token_store() -> TokenStore:
    return KeyringTokenStore()
