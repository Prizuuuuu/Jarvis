"""Filesystem sandbox: every path a tool touches must resolve inside an allowed root.

Resolution happens *before* the check, so `..`, absolute paths, drive letters and symlinks
pointing outside the workspace are all rejected.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from jarvis.errors import SecurityViolation


class PathGuard:
    def __init__(self, allowed_roots: Iterable[Path], denied_top_level: Iterable[str] = ()) -> None:
        self.roots = [Path(r).resolve() for r in allowed_roots]
        if not self.roots:
            raise ValueError("PathGuard needs at least one allowed root")
        # First-level entries of the primary root that are never accessible (code, config,
        # runtime data, .git...). Compared case-insensitively because Windows paths are.
        self.denied_top_level = {n.lower() for n in denied_top_level}

    def resolve(self, user_path: str | Path, base: Path | None = None) -> Path:
        """Return the resolved absolute path, or raise SecurityViolation."""
        raw = str(user_path)
        if "\x00" in raw:
            raise SecurityViolation("null byte in path")
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = (base or self.roots[0]) / candidate
        resolved = candidate.resolve()
        root = next((r for r in self.roots if resolved == r or resolved.is_relative_to(r)), None)
        if root is None:
            raise SecurityViolation(f"path outside allowed workspace: {raw}")
        rel_parts = resolved.relative_to(root).parts
        if root == self.roots[0] and rel_parts and rel_parts[0].lower() in self.denied_top_level:
            raise SecurityViolation(f"path in protected directory: {raw}")
        if resolved.name.lower().startswith(".env"):
            raise SecurityViolation("access to environment files is not allowed")
        return resolved

    def is_allowed(self, user_path: str | Path) -> bool:
        try:
            self.resolve(user_path)
        except SecurityViolation:
            return False
        return True
