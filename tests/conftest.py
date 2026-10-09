from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from jarvis.config import Config, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """A throwaway vault with the real default config and a few notes."""
    (tmp_path / "config").mkdir()
    shutil.copy(REPO_ROOT / "config" / "default.yaml", tmp_path / "config" / "default.yaml")
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / "Proyectos").mkdir()
    (tmp_path / "Proyectos" / "X.md").write_text("# Proyecto X\nEstado: en curso.\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "code.md").write_text("internal", encoding="utf-8")
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-test-secret-value-123456\n", encoding="utf-8")
    return tmp_path


@pytest.fixture
def config(vault: Path) -> Config:
    return load_config(root=vault, environ={})
