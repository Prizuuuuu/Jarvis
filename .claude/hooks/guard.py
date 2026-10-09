"""Claude Code PreToolUse guard for this repo.

Blocks (exit code 2, reason on stderr):
  - writing secret-shaped values into any file except .env
  - shell commands that could destroy the vault or publish history
Policy only — no business logic lives here.
"""

from __future__ import annotations

import json
import re
import sys

SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"sk-[A-Za-z0-9]{32,}"),
    re.compile(r"(?i)\b(FISH_API_KEY|ANTHROPIC_API_KEY|LLM_API_KEY)[ \t]*=[ \t]*['\"]?[A-Za-z0-9_\-]{12,}"),
]

DANGEROUS_COMMANDS = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r)\b"), "recursive force delete"),
    (re.compile(r"(?i)\bRemove-Item\b.*-Recurse"), "recursive delete"),
    (re.compile(r"(?i)\b(rd|rmdir)\s+/s\b"), "recursive delete"),
    (re.compile(r"(?i)\bdel\s+/[sq]"), "bulk delete"),
    (re.compile(r"\bgit\s+push\b.*(--force|-f\b)"), "force push"),
    (re.compile(r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f)"), "discards working tree"),
    (re.compile(r"\bgit\s+add\b.*\.env\b(?!\.example)"), "staging .env"),
    (re.compile(r"(?i)\bformat\s+[a-z]:"), "disk format"),
]


def check(payload: dict[str, object]) -> str | None:
    tool = str(payload.get("tool_name", ""))
    data = payload.get("tool_input") or {}
    if not isinstance(data, dict):
        return None

    if tool in {"Write", "Edit", "MultiEdit", "NotebookEdit"}:
        path = str(data.get("file_path", "")).replace("\\", "/")
        if path.rsplit("/", 1)[-1] == ".env":
            return None
        text = " ".join(str(data.get(k, "")) for k in ("content", "new_string", "new_source"))
        for edit in data.get("edits", []) or []:
            if isinstance(edit, dict):
                text += " " + str(edit.get("new_string", ""))
        if any(p.search(text) for p in SECRET_PATTERNS):
            return f"Blocked: secret-like value in {path}. Secrets belong only in .env."

    if tool in {"Bash", "PowerShell"}:
        command = str(data.get("command", ""))
        for pattern, reason in DANGEROUS_COMMANDS:
            if pattern.search(command):
                return f"Blocked: {reason}. This repo is an Obsidian vault; ask the user to run it manually."
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    reason = check(payload)
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
