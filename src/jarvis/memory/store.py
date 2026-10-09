"""Human-readable long-term memory written as Obsidian notes under `vault.memory_dir`.

Rules (see .claude/rules/memory.md): not everything is memory; persist only explicit requests or
candidates above `memory.minimum_importance`; never invent; never touch notes outside memory_dir.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from jarvis.memory.notes import split_frontmatter
from jarvis.retrieval.index import VaultIndex

KIND_FOLDERS = {
    "preference": "preferences",
    "fact": "facts",
    "episode": "episodes",
    "procedure": "procedures",
    "temporary": "temporary",
}

README = """---
type: system
---
# JARVIS

Carpeta de memoria de JARVIS. Todo aquí es Markdown normal: puedes leerlo, editarlo o borrarlo.

- `profile.md` — quién eres y cómo trabajas. Lo que JARVIS no sabe queda como `unknown`.
- `memories/` — recuerdos que JARVIS guardó (preferencias, hechos, episodios, procedimientos, temporales).

JARVIS no escribe fuera de esta carpeta salvo que se lo pidas.
"""

PROFILE = """---
type: profile
name: unknown
location: unknown
language: {language}
working_hours: unknown
communication_style: unknown
---
# Perfil

## Quién soy
unknown

## Cómo trabajo
unknown

## Objetivos
unknown

## Proyectos actuales
unknown

## Rutinas
unknown

## Personas importantes
unknown
"""


@dataclass(frozen=True)
class MemoryResult:
    written: bool
    path: str | None = None
    reason: str = ""


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", text))


def _slug(text: str, words: int = 6) -> str:
    return "-".join(_normalize(text).split()[:words])[:60] or "memoria"


class MemoryStore:
    def __init__(self, vault_root: Path, memory_dir: str, index: VaultIndex,
                 minimum_importance: float = 0.75, language: str = "es") -> None:
        self.vault_root = vault_root.resolve()
        self.root = (self.vault_root / memory_dir).resolve()
        if not self.root.is_relative_to(self.vault_root):
            raise ValueError("memory_dir must be inside the vault")
        self.memory_dir = memory_dir
        self.index = index
        self.minimum_importance = minimum_importance
        self.language = language

    @property
    def profile_path(self) -> Path:
        return self.root / "profile.md"

    def init(self) -> list[str]:
        """Create the memory folder skeleton. Never overwrites existing files."""
        created = []
        self.root.mkdir(parents=True, exist_ok=True)
        for path, content in ((self.root / "README.md", README),
                              (self.profile_path, PROFILE.format(language=self.language))):
            if not path.exists():
                path.write_text(content, encoding="utf-8")
                self.index.update_file(path)
                created.append(path.relative_to(self.vault_root).as_posix())
        return created

    def is_initialized(self) -> bool:
        return self.profile_path.is_file()

    def known_profile(self) -> dict[str, Any]:
        if not self.profile_path.is_file():
            return {}
        fm, _, _ = split_frontmatter(self.profile_path.read_text(encoding="utf-8"))
        return {k: v for k, v in fm.items() if k != "type" and v not in (None, "", "unknown")}

    def _existing(self, kind: str) -> list[Path]:
        folder = self.root / "memories" / KIND_FOLDERS[kind]
        return sorted(folder.glob("*.md")) if folder.is_dir() else []

    def find_duplicate(self, kind: str, content: str) -> Path | None:
        target = _normalize(content)
        for path in self._existing(kind):
            _, body, _ = split_frontmatter(path.read_text(encoding="utf-8"))
            if _normalize(body) == target:
                return path
        return None

    def remember(
        self,
        content: str,
        kind: str,
        *,
        importance: float,
        confidence: float = 0.9,
        category: str | None = None,
        source: str = "conversation",
        explicit: bool = False,
        expires_days: int | None = None,
        today: date | None = None,
    ) -> MemoryResult:
        content = content.strip()
        if kind not in KIND_FOLDERS:
            return MemoryResult(False, reason=f"unknown kind: {kind}")
        if not content:
            return MemoryResult(False, reason="empty content")
        if not explicit and importance < self.minimum_importance:
            return MemoryResult(False, reason=f"importance {importance} below threshold {self.minimum_importance}")
        duplicate = self.find_duplicate(kind, content)
        if duplicate:
            return MemoryResult(False, duplicate.relative_to(self.vault_root).as_posix(), "already remembered")

        today = today or date.today()
        if kind == "temporary" and not expires_days:
            expires_days = 7
        frontmatter = {
            "type": "memory",
            "category": category or kind,
            "kind": kind,
            "importance": round(float(importance), 2),
            "confidence": round(float(confidence), 2),
            "source": source,
            "created": today.isoformat(),
            "updated": today.isoformat(),
            "expires": (today + timedelta(days=expires_days)).isoformat() if expires_days else None,
        }
        folder = self.root / "memories" / KIND_FOLDERS[kind]
        folder.mkdir(parents=True, exist_ok=True)
        base = f"{today.isoformat()}-{_slug(content)}"
        path = folder / f"{base}.md"
        n = 2
        while path.exists():
            path = folder / f"{base}-{n}.md"
            n += 1
        header = yaml.safe_dump(frontmatter, allow_unicode=True, sort_keys=False).strip()
        path.write_text(f"---\n{header}\n---\n{content}\n", encoding="utf-8")
        self.index.update_file(path)
        return MemoryResult(True, path.relative_to(self.vault_root).as_posix())

    def list(self) -> list[dict[str, Any]]:
        rows = self.index.query(
            "SELECT path, title, importance, expires, frontmatter FROM notes "
            "WHERE note_type='memory' AND path LIKE ? ORDER BY path DESC",
            (self.memory_dir.strip("/") + "/%",),
        )
        return [dict(r) for r in rows]
