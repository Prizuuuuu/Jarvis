"""Configuration loading.

Order (later wins): config/default.yaml -> config/local.yaml -> CLI overrides.
Secrets come only from the environment / .env and are kept in `Secrets`, never in `Config.raw`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from jarvis.errors import ConfigError

SECRET_ENV_VARS = (
    "ANTHROPIC_API_KEY", "LLM_API_KEY", "OLLAMA_API_KEY", "FISH_API_KEY",
    "TELEGRAM_BOT_TOKEN", "CALENDAR_ICS_URL",
    # Identifiers are kept here too so they are masked in logs and `jarvis config`.
    "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "SPOTIFY_CLIENT_ID",
    "GCAL_SCRIPT_URL", "GCAL_SCRIPT_SECRET",
)


def set_env_value(env_path: Path, key: str, value: str) -> None:
    """Create or replace `KEY=value` in .env without touching other lines (used by setup commands)."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    out, found = [], False
    for line in lines:
        if line.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{key}={value}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def find_project_root(start: Path | None = None) -> Path:
    """Walk up from `start` until a directory containing config/default.yaml is found."""
    here = (start or Path.cwd()).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "config" / "default.yaml").is_file():
            return candidate
    # Installed package fallback: src/jarvis/config.py -> project root is three levels up.
    pkg_root = Path(__file__).resolve().parents[2]
    if (pkg_root / "config" / "default.yaml").is_file():
        return pkg_root
    raise ConfigError(f"config/default.yaml not found from {here}")


def load_dotenv(path: Path) -> dict[str, str]:
    """Minimal .env parser (KEY=VALUE, # comments). Avoids a dependency for ~10 lines."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass(frozen=True)
class Secrets:
    """Secret values. `__repr__` is masked so they cannot leak through logging or tracebacks."""

    values: dict[str, str] = field(default_factory=dict)

    def get(self, name: str) -> str | None:
        return self.values.get(name) or None

    def is_set(self, name: str) -> bool:
        return bool(self.get(name))

    def __repr__(self) -> str:
        return f"Secrets({', '.join(f'{k}=***' for k in self.values if self.values[k])})"

    __str__ = __repr__


@dataclass(frozen=True)
class Config:
    root: Path
    raw: dict[str, Any]
    secrets: Secrets

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    @property
    def language(self) -> str:
        return str(self.get("assistant.language", "es"))

    @property
    def vault_root(self) -> Path:
        return (self.root / str(self.get("vault.root", "."))).resolve()

    @property
    def data_dir(self) -> Path:
        return (self.root / str(self.get("storage.data_dir", ".jarvis"))).resolve()

    @property
    def allowed_dirs(self) -> list[Path]:
        extra = [Path(p) for p in self.get("workspace.extra_allowed_dirs", []) or []]
        return [self.vault_root, *[(self.root / p).resolve() for p in extra]]


def load_config(
    root: Path | None = None,
    overrides: dict[str, Any] | None = None,
    environ: dict[str, str] | None = None,
) -> Config:
    root = root or find_project_root()
    raw: dict[str, Any] = {}
    for name in ("default.yaml", "local.yaml"):
        path = root / "config" / name
        if path.is_file():
            try:
                data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError as exc:
                raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
            if not isinstance(data, dict):
                raise ConfigError(f"{path} must contain a mapping")
            raw = deep_merge(raw, data)
    if overrides:
        raw = deep_merge(raw, overrides)
    # Provider-specific limits (e.g. a 1M-context cloud model can take far more context than a local 8k one).
    provider = str((raw.get("llm") or {}).get("provider", ""))
    limits = (((raw.get("llm") or {}).get(provider) or {}).get("limits") or {})
    if isinstance(limits, dict) and limits:
        raw = deep_merge(raw, limits)

    env = dict(load_dotenv(root / ".env"))
    env.update(environ if environ is not None else os.environ)
    secrets = Secrets({k: env[k] for k in SECRET_ENV_VARS if env.get(k)})
    # Non-secret env settings that are still useful.
    tts_cfg = ((raw.get("voice") or {}).get("tts") or {})
    if env.get("FISH_VOICE_ID") and not tts_cfg.get("voice_id"):
        raw = deep_merge(raw, {"voice": {"tts": {"voice_id": env["FISH_VOICE_ID"]}}})
    return Config(root=root, raw=raw, secrets=secrets)
