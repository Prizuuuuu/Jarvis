import os
import time
from datetime import date
from pathlib import Path

import pytest

from jarvis.app import build_index
from jarvis.config import Config
from jarvis.retrieval.index import VaultIndex
from jarvis.retrieval.search import query_terms, search


@pytest.fixture
def index(config: Config, vault: Path) -> VaultIndex:
    (vault / "Proyectos" / "Atlas.md").write_text(
        "---\ntags: [cliente]\n---\n# Atlas\n\n## Estado\nEl proyecto Atlas está retrasado dos días.\n\n"
        "## Tareas\n- [ ] Enviar propuesta a Ana 📅 2026-10-05\n", encoding="utf-8")
    (vault / "Personas").mkdir()
    (vault / "Personas" / "Ana.md").write_text("# Ana\nAna es la clienta del proyecto Atlas.\n", encoding="utf-8")
    (vault / "Recetas.md").write_text("# Recetas\nArepas con queso.\n", encoding="utf-8")
    idx = build_index(config)
    idx.update()
    return idx


def test_excluded_and_hidden_dirs_are_not_indexed(index: VaultIndex) -> None:
    paths = {r["path"] for r in index.query("SELECT path FROM notes")}
    assert "Proyectos/Atlas.md" in paths
    assert not any(p.startswith(("src/", ".obsidian", "config/")) for p in paths)


def test_incremental_update(index: VaultIndex, vault: Path) -> None:
    stats = index.update()
    assert (stats.added, stats.updated, stats.removed) == (0, 0, 0) and stats.unchanged >= 3

    note = vault / "Recetas.md"
    note.write_text("# Recetas\nCachapas.\n", encoding="utf-8")
    os.utime(note, (time.time() + 5, time.time() + 5))
    (vault / "Nueva.md").write_text("nueva", encoding="utf-8")
    (vault / "Personas" / "Ana.md").unlink()
    stats = index.update()
    assert (stats.added, stats.updated, stats.removed) == (1, 1, 1)
    assert search(index, "cachapas")[0].path == "Recetas.md"
    assert search(index, "arepas") == []


def test_touch_without_content_change_is_cheap(index: VaultIndex, vault: Path) -> None:
    note = vault / "Recetas.md"
    os.utime(note, (time.time() + 10, time.time() + 10))
    stats = index.update()
    assert stats.updated == 0


def test_rebuild(index: VaultIndex) -> None:
    before = index.counts()
    stats = index.rebuild()
    assert index.counts() == before and stats.added == before["notes"]


def test_search_ranks_sections_and_explains(index: VaultIndex) -> None:
    hits = search(index, "¿Cómo va el proyecto Atlas?")
    assert hits[0].path == "Proyectos/Atlas.md"
    assert "retrasado" in hits[0].snippet
    assert "bm25" in hits[0].reasons and "title" in hits[0].reasons


def test_search_plural_and_accents(index: VaultIndex) -> None:
    assert {h.path for h in search(index, "proyectos")} >= {"Proyectos/Atlas.md", "Proyectos/X.md"}
    assert search(index, "esta retrasado")  # accent-insensitive: "está"


def test_filters(index: VaultIndex) -> None:
    assert {h.path for h in search(index, "Atlas", tag="cliente")} == {"Proyectos/Atlas.md"}
    assert {h.path for h in search(index, "Atlas", folder="Personas")} == {"Personas/Ana.md"}


def test_stopword_only_query_returns_nothing(index: VaultIndex) -> None:
    assert query_terms("¿qué es lo que?") == []
    assert search(index, "¿qué es lo que?") == []


def test_fts_syntax_cannot_be_injected(index: VaultIndex) -> None:
    assert isinstance(search(index, 'Atlas" OR text:* NEAR( -- '), list)


def test_open_tasks(index: VaultIndex) -> None:
    rows = index.open_tasks(until=date(2026, 10, 5), include_undated=False)
    assert [r["text"] for r in rows] == ["Enviar propuesta a Ana 📅 2026-10-05"]
