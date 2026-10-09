"""User-facing error model.

Every error that may reach the user carries a stable `code` (looked up in i18n for a friendly
message) plus developer detail that only goes to the logs. Stack traces never reach the user.
"""

from __future__ import annotations


class JarvisError(Exception):
    """Base error. `code` maps to an i18n message; `detail` is for logs only."""

    code = "error.unexpected"

    def __init__(self, detail: str = "", *, code: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if code:
            self.code = code


class ConfigError(JarvisError):
    code = "error.config"


class ProviderNotConfigured(JarvisError):
    code = "error.provider_not_configured"


class ProviderError(JarvisError):
    code = "error.provider"


class SecurityViolation(JarvisError):
    """A request tried to leave the allowed workspace or bypass policy."""

    code = "error.security"


class ToolError(JarvisError):
    code = "error.tool"
