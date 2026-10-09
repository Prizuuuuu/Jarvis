from pathlib import Path

from jarvis.cli import main
from jarvis.config import Config, deep_merge, load_config


def test_defaults_and_secret_from_dotenv(config: Config) -> None:
    assert config.language == "es"
    assert config.secrets.get("ANTHROPIC_API_KEY") == "sk-ant-test-secret-value-123456"
    assert "sk-ant" not in repr(config.secrets)
    assert "sk-ant" not in str(config.raw)


def test_local_override_wins(vault: Path) -> None:
    (vault / "config" / "local.yaml").write_text("assistant:\n  language: en\n", encoding="utf-8")
    config = load_config(root=vault, environ={})
    assert config.language == "en"
    assert config.get("assistant.name") == "JARVIS"


def test_environment_overrides_dotenv(vault: Path) -> None:
    config = load_config(root=vault, environ={"ANTHROPIC_API_KEY": "from-env-123456"})
    assert config.secrets.get("ANTHROPIC_API_KEY") == "from-env-123456"


def test_generic_key_is_never_sent_to_anthropic(vault: Path) -> None:
    from jarvis.providers.llm.factory import create_llm_provider

    (vault / ".env").write_text("LLM_API_KEY=some-other-vendor-key-123456\n", encoding="utf-8")
    config = load_config(root=vault, environ={}, overrides={"llm": {"provider": "anthropic"}})
    assert create_llm_provider(config).health()[0] is False


def test_deep_merge_nested() -> None:
    assert deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"c": 3}}) == {"a": {"b": 1, "c": 3}}


def test_cli_config_masks_secrets(vault: Path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(vault)
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "sk-ant-test-secret-value-123456" not in out
    assert "ANTHROPIC_API_KEY = ********configured********" in out
