from __future__ import annotations

from jarvis.config import Config
from jarvis.errors import ConfigError
from jarvis.providers.llm.base import LLMProvider


def _ollama(config: Config) -> LLMProvider:
    from jarvis.providers.llm.ollama_provider import OllamaProvider

    return OllamaProvider(
        base_url=str(config.get("llm.ollama.base_url", "http://127.0.0.1:11434")),
        routes=dict(config.get("llm.ollama.routes", {})),
        timeout_seconds=float(config.get("llm.timeout_seconds", 120)),
        num_ctx=int(config.get("llm.ollama.num_ctx", 8192)),
        keep_alive=str(config.get("llm.ollama.keep_alive", "10m")),
    )


def create_llm_provider(config: Config) -> LLMProvider:
    name = str(config.get("llm.provider", "ollama"))
    if name == "ollama":
        return _ollama(config)
    if name == "anthropic":
        from jarvis.providers.llm.anthropic_provider import AnthropicProvider
        from jarvis.providers.llm.resilient import ResilientProvider, UsageLedger

        cfg = config.get("llm.anthropic", {}) or {}
        primary = AnthropicProvider(
            api_key=config.secrets.get("ANTHROPIC_API_KEY"),
            routes=dict(cfg.get("routes", {})),
            timeout_seconds=float(config.get("llm.timeout_seconds", 120)),
        )
        ledger = UsageLedger(config.data_dir / "usage.json", dict(cfg.get("prices", {})))
        fallback = _ollama(config) if cfg.get("fallback_to_local", True) else None
        daily = cfg.get("daily_budget_usd")
        monthly = cfg.get("monthly_budget_usd")
        return ResilientProvider(primary, fallback, ledger,
                                 daily_budget=float(daily) if daily is not None else None,
                                 monthly_budget=float(monthly) if monthly is not None else None)
    if name == "scripted":
        from jarvis.providers.llm.scripted import ScriptedProvider

        return ScriptedProvider()
    raise ConfigError(f"unknown llm.provider: {name}")
