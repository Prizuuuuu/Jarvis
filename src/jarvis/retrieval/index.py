"""Incremental SQLite/FTS5 index of the vault. Derived data: safe to delete and rebuild at any time."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from jarvis.memory.notes import ParsedNote, parse_note
from jarvis.security.paths import PathGuard

logger = logging.getLogger("jarvis.index")

SCHEMA_VERSION = "1"
MAX_NOTE_BYTES = 2_000_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS notes(
    path TEXT PRIMARY KEY, mtime REAL, size INTEGER, hash TEXT, title TEXT, tags TEXT,
    frontmatter TEXT, note_type TEXT, importance REAL, expires TEXT, indexed_at REAL);
CREATE TABLE IF NOT EXISTS sections(
    id INTEGER PRIMARY KEY, path TEXT, heading TEXT, level INTEGER, ordinal INTEGER, text TEXT);
CREATE INDEX IF NOT EXISTS sections_path ON sections(path);
CREATE VIRTUAL TABLE IF NOT EXISTS sections_fts USING fts5(
    title, heading, tags, text, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS tasks(
    id INTEGER PRIMARY KEY, path TEXT, line INTEGER, heading TEXT, text TEXT, done INTEGER, due TEXT);
CREATE INDEX IF NOT EXISTS tasks_path ON tasks(path);
"""


@dataclass(frozen=True)
class IndexStats:
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    ms: float = 0.0


def _json_default(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class VaultIndex:
    def __init__(self, db_path: Path, vault_root: Path, guard: PathGuard) -> None:
        self.db_path = db_path
        self.vault_root = vault_root.resolve()
        self.guard = guard
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # Tools run on worker threads; one connection guarded by a lock is enough for one user.
        self._lock = threading.RLock()
        self.conn = self._connect()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA)
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None:
            conn.execute("INSERT INTO meta VALUES('schema_version', ?)", (SCHEMA_VERSION,))
            conn.commit()
        elif row["value"] != SCHEMA_VERSION:
            conn.close()
            self.db_path.unlink()
            return self._connect()
        return conn

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # --- scanning -----------------------------------------------------------------------------

    def iter_note_paths(self) -> list[Path]:
        found: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(self.vault_root):
            current = Path(dirpath)
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and self.guard.is_allowed(current / d)
            ]
            for name in filenames:
                if name.lower().endswith(".md") and not name.startswith("."):
                    path = current / name
                    if self.guard.is_allowed(path):
                        found.append(path)
        return found

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.vault_root).as_posix()

    def update(self) -> IndexStats:
        """Index new/changed notes and drop deleted ones. Unchanged files cost one stat() call."""
        start = time.perf_counter()
        added = updated = unchanged = 0
        with self._lock:
            known = {
                r["path"]: (r["mtime"], r["size"], r["hash"])
                for r in self.conn.execute("SELECT path, mtime, size, hash FROM notes")
            }
            seen: set[str] = set()
            for path in self.iter_note_paths():
                rel = self.rel(path)
                seen.add(rel)
                try:
                    st = path.stat()
                except OSError:
                    continue
                if st.st_size > MAX_NOTE_BYTES:
                    continue
                prev = known.get(rel)
                if prev and prev[0] == st.st_mtime and prev[1] == st.st_size:
                    unchanged += 1
                    continue
                raw = path.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                if prev and prev[2] == digest:
                    self.conn.execute("UPDATE notes SET mtime=?, size=? WHERE path=?", (st.st_mtime, st.st_size, rel))
                    unchanged += 1
                    continue
                self._index_note(rel, raw.decode("utf-8", errors="replace"), st.st_mtime, st.st_size, digest)
                if prev:
                    updated += 1
                else:
                    added += 1
            removed = [p for p in known if p not in seen]
            for rel in removed:
                self._delete(rel)
            self.conn.commit()
        stats = IndexStats(added, updated, len(removed), unchanged, round((time.perf_counter() - start) * 1000, 1))
        logger.info("index updated", extra={"fields": vars(stats)})
        return stats

    def update_file(self, path: Path) -> None:
        """Re-index a single note right after JARVIS writes it."""
        path = self.guard.resolve(path)
        rel = self.rel(path)
        with self._lock:
            if not path.is_file():
                self._delete(rel)
            else:
                raw = path.read_bytes()
                st = path.stat()
                self._index_note(rel, raw.decode("utf-8", errors="replace"), st.st_mtime, st.st_size,
                                 hashlib.sha256(raw).hexdigest())
            self.conn.commit()

    def rebuild(self) -> IndexStats:
        with self._lock:
            self.conn.close()
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
            self.conn = self._connect()
        return self.update()

    # --- writes -------------------------------------------------------------------------------

    def _delete(self, rel: str) -> None:
        ids = [r[0] for r in self.conn.execute("SELECT id FROM sections WHERE path=?", (rel,))]
        self.conn.executemany("DELETE FROM sections_fts WHERE rowid=?", [(i,) for i in ids])
        self.conn.execute("DELETE FROM sections WHERE path=?", (rel,))
        self.conn.execute("DELETE FROM tasks WHERE path=?", (rel,))
        self.conn.execute("DELETE FROM notes WHERE path=?", (rel,))

    def _index_note(self, rel: str, text: str, mtime: float, size: int, digest: str) -> None:
        note: ParsedNote = parse_note(rel, text)
        fm = note.frontmatter
        self._delete(rel)
        expires = fm.get("expires")
        self.conn.execute(
            "INSERT INTO notes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (rel, mtime, size, digest, note.title, json.dumps(note.tags, ensure_ascii=False),
             json.dumps(fm, ensure_ascii=False, default=_json_default), str(fm.get("type") or "note"),
             _float(fm.get("importance")), str(expires) if expires else None, time.time()),
        )
        tags_text = " ".join(note.tags)
        for section in note.sections:
            cur = self.conn.execute(
                "INSERT INTO sections(path, heading, level, ordinal, text) VALUES(?,?,?,?,?)",
                (rel, section.heading, section.level, section.ordinal, section.text),
            )
            self.conn.execute(
                "INSERT INTO sections_fts(rowid, title, heading, tags, text) VALUES(?,?,?,?,?)",
                (cur.lastrowid, note.title, section.heading, tags_text, section.text),
            )
        self.conn.executemany(
            "INSERT INTO tasks(path, line, heading, text, done, due) VALUES(?,?,?,?,?,?)",
            [(rel, t.line, t.heading, t.text, int(t.done), t.due.isoformat() if t.due else None) for t in note.tasks],
        )

    # --- reads --------------------------------------------------------------------------------

    def query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.conn.execute(sql, params))

    def counts(self) -> dict[str, int]:
        with self._lock:
            return {
                table: int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608
                for table in ("notes", "sections", "tasks")
            }

    def open_tasks(
        self, *, until: date | None = None, include_undated: bool = True, limit: int = 30
    ) -> list[sqlite3.Row]:
        sql = "SELECT path, line, heading, text, due FROM tasks WHERE done=0"
        params: list[Any] = []
        clauses = []
        if until is not None:
            clauses.append("(due IS NOT NULL AND due <= ?)")
            params.append(until.isoformat())
        if include_undated:
            clauses.append("due IS NULL")
        if clauses:
            sql += " AND (" + " OR ".join(clauses) + ")"
        sql += " ORDER BY due IS NULL, due, path, line LIMIT ?"
        params.append(limit)
        return self.query(sql, tuple(params))
