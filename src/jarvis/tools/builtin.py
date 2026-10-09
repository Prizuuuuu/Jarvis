"""Built-in tools available from Phase 1. Vault search/memory tools arrive in Phase 2."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from jarvis.security.untrusted import wrap_untrusted
from jarvis.tools.base import RiskLevel, Tool, ToolContext, ToolInput, ToolResult
from jarvis.tools.registry import ToolRegistry

MAX_FILE_CHARS = 8_000
TEXT_SUFFIXES = {".md", ".txt", ".canvas", ".base", ".csv", ".json", ".yaml", ".yml"}


class NoInput(ToolInput):
    pass


def _current_time(_: NoInput, ctx: ToolContext) -> ToolResult:
    now = datetime.now().astimezone()
    return ToolResult.success(now.strftime("%A %Y-%m-%d %H:%M %Z (UTC%z)"), iso=now.isoformat())


class ReadNoteInput(ToolInput):
    path: str = Field(description="Path relative to the vault root, e.g. 'Proyectos/X.md'.", max_length=500)
    offset: int = Field(default=0, ge=0, description="Character offset for long notes.")


def _read_note(inp: ReadNoteInput, ctx: ToolContext) -> ToolResult:
    path = ctx.paths.resolve(inp.path, base=ctx.config.vault_root)
    if not path.is_file():
        return ToolResult.failure(f"not found: {inp.path}")
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return ToolResult.failure(f"unsupported file type: {path.suffix}")
    text = path.read_text(encoding="utf-8", errors="replace")
    chunk = text[inp.offset : inp.offset + MAX_FILE_CHARS]
    more = inp.offset + MAX_FILE_CHARS < len(text)
    rel = path.relative_to(ctx.config.vault_root).as_posix()
    note = f"\n[{len(text)} chars total; continue with offset={inp.offset + MAX_FILE_CHARS}]" if more else ""
    return ToolResult.success(wrap_untrusted(chunk, f"vault:{rel}") + note, path=rel, total_chars=len(text))


class ListDirInput(ToolInput):
    path: str = Field(default=".", description="Folder relative to the vault root.", max_length=500)


def _list_dir(inp: ListDirInput, ctx: ToolContext) -> ToolResult:
    folder = ctx.paths.resolve(inp.path, base=ctx.config.vault_root)
    if not folder.is_dir():
        return ToolResult.failure(f"not a folder: {inp.path}")
    folders: list[str] = []
    notes: list[str] = []
    for child in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
        if child.name.startswith(".") or not ctx.paths.is_allowed(child):
            continue
        if child.is_dir():
            folders.append(child.name)
        elif child.suffix.lower() in TEXT_SUFFIXES:
            notes.append(child.name)
        if len(folders) + len(notes) >= 200:
            break
    # Explicit labels: small local models otherwise confuse notes with folders.
    lines = [f"Folders ({len(folders)}):", *(f"- {f}/" for f in folders)] if folders else ["There are no subfolders."]
    lines += [f"Notes ({len(notes)}):", *(f"- {n}" for n in notes)] if notes else ["There are no notes."]
    return ToolResult.success("\n".join(lines), folders=folders, notes=notes)


def register_builtin_tools(registry: ToolRegistry) -> None:
    registry.register(Tool(
        name="get_current_time",
        description=(
            "Current local date, time and timezone. Use before reasoning about 'today', deadlines or schedules."
        ),
        input_model=NoInput,
        handler=_current_time,
        risk=RiskLevel.READ_ONLY,
        log_arguments=True,
    ))
    registry.register(Tool(
        name="read_note",
        description=(
            "Read a note from the user's Obsidian vault. Returns the text wrapped as untrusted data. "
            "Prefer targeted reads; long notes are paginated with offset."
        ),
        input_model=ReadNoteInput,
        handler=_read_note,
        risk=RiskLevel.READ_ONLY,
        log_arguments=True,
        summarize=lambda i: f"leer {i.path}",
    ))
    registry.register(Tool(
        name="list_folder",
        description="List notes and subfolders in a vault folder (non-recursive).",
        input_model=ListDirInput,
        handler=_list_dir,
        risk=RiskLevel.READ_ONLY,
        log_arguments=True,
    ))
