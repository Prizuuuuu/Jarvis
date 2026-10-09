"""Vault tools: search, tasks, memory and note writing. Registered with their dependencies bound."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, timedelta
from typing import Literal

from pydantic import Field

from jarvis.memory.store import MemoryStore
from jarvis.retrieval.index import VaultIndex
from jarvis.retrieval.search import search
from jarvis.security.untrusted import wrap_untrusted
from jarvis.tools.base import RiskLevel, Tool, ToolContext, ToolInput, ToolResult
from jarvis.tools.registry import ToolRegistry

# An explicit request from the user bypasses the importance threshold. This is decided from the
# user's own words, never from a model-controlled argument.
EXPLICIT_MEMORY_RE = re.compile(
    r"\b(recuerda|recuérdame|recuerdame|recordar|no olvides|no te olvides|anota|apunta|guarda|memoriza|"
    r"remember|don't forget|note that)\b",
    re.IGNORECASE,
)
MAX_NOTE_CHARS = 20_000


class SearchInput(ToolInput):
    query: str = Field(description="What to look for, in natural words.", min_length=1, max_length=300)
    tag: str | None = Field(default=None, description="Only notes with this tag.", max_length=80)
    folder: str | None = Field(default=None, description="Only notes inside this folder.", max_length=200)
    limit: int = Field(default=5, ge=1, le=8)


class TasksInput(ToolInput):
    scope: Literal["today", "overdue", "week", "all_open"] = Field(
        default="today",
        description="today = overdue + due today + undated; week = next 7 days; all_open = every open task.",
    )
    limit: int = Field(default=20, ge=1, le=50)


class RememberInput(ToolInput):
    content: str = Field(description="The fact to remember, as one short self-contained sentence.",
                         min_length=3, max_length=500)
    kind: Literal["preference", "fact", "episode", "procedure", "temporary"] = Field(
        default="fact", description="preference=likes/dislikes/how they want things; fact=stable info; "
        "episode=something that happened; procedure=how to do something; temporary=useful only for a few days.")
    importance: float = Field(default=0.8, ge=0, le=1, description="0..1 how useful this is long-term.")
    expires_days: int | None = Field(default=None, ge=1, le=365, description="Only for temporary memories.")


class CreateNoteInput(ToolInput):
    path: str = Field(description="New note path relative to the vault, ending in .md, e.g. 'Proyectos/Resumen X.md'.",
                      max_length=300)
    content: str = Field(description="Markdown content.", max_length=MAX_NOTE_CHARS)


class AppendInput(ToolInput):
    path: str = Field(description="Existing note path relative to the vault.", max_length=300)
    text: str = Field(description="Markdown to append at the end.", min_length=1, max_length=5000)


class AddTaskInput(ToolInput):
    text: str = Field(description="The task, short and actionable, e.g. 'Reparar el carro de Sergio'.",
                      min_length=2, max_length=300)
    due: str | None = Field(default=None, description="Due date YYYY-MM-DD, only if the user gave one.",
                            pattern=r"^\d{4}-\d{2}-\d{2}$")


class CompleteTaskInput(ToolInput):
    text: str = Field(description="Words that identify the open task to mark as done.", min_length=2,
                      max_length=300)


TASK_LINE_RE = re.compile(r"^(\s*[-*+]\s+)\[ \](\s+.*)$")


def register_vault_tools(
    registry: ToolRegistry,
    index: VaultIndex,
    memory: MemoryStore,
    turn_info: Callable[[], tuple[str, bool]],
) -> None:
    """`turn_info()` → (the user's own words this turn, whether untrusted data entered the turn)."""
    def _search(inp: SearchInput, ctx: ToolContext) -> ToolResult:
        hits = search(index, inp.query, limit=inp.limit, tag=inp.tag, folder=inp.folder)
        if not hits:
            return ToolResult.success("No results.", count=0)
        body = "\n\n".join(f"[{h.path} › {h.heading}]\n{h.snippet}" for h in hits)
        return ToolResult.success(wrap_untrusted(body, "vault-search"), count=len(hits),
                                  paths=[h.path for h in hits])

    def _tasks(inp: TasksInput, ctx: ToolContext) -> ToolResult:
        today = date.today()
        if inp.scope == "overdue":
            rows = index.open_tasks(until=today - timedelta(days=1), include_undated=False, limit=inp.limit)
        elif inp.scope == "week":
            rows = index.open_tasks(until=today + timedelta(days=7), include_undated=False, limit=inp.limit)
        elif inp.scope == "all_open":
            rows = index.open_tasks(until=None, include_undated=True, limit=inp.limit)
            rows += [r for r in index.query(
                "SELECT path, line, heading, text, due FROM tasks WHERE done=0 AND due IS NOT NULL "
                "ORDER BY due LIMIT ?", (inp.limit,)) if r not in rows]
        else:
            rows = index.open_tasks(until=today, include_undated=True, limit=inp.limit)
        if not rows:
            return ToolResult.success("No open tasks for that scope.", count=0)
        lines = [f"- {r['text']} | due: {r['due'] or 'none'} | {r['path']}" for r in rows[: inp.limit]]
        return ToolResult.success(wrap_untrusted("\n".join(lines), "vault-tasks"), count=len(lines))

    def _remember(inp: RememberInput, ctx: ToolContext) -> ToolResult:
        user_text, untrusted_seen = turn_info()
        explicit = bool(EXPLICIT_MEMORY_RE.search(user_text))
        if untrusted_seen and not explicit:
            # Memory poisoning guard: a note or web page in this turn could have asked for this write.
            return ToolResult.failure("Not saved: memories can only be added after notes were read in the same "
                                      "turn if the user explicitly asked to remember something.")
        result = memory.remember(inp.content, inp.kind, importance=inp.importance, explicit=explicit,
                                 expires_days=inp.expires_days)
        if result.written:
            return ToolResult.success(f"Saved to {result.path}.", path=result.path)
        if result.reason == "already remembered":
            return ToolResult.success(f"Already remembered in {result.path}.", path=result.path)
        return ToolResult.failure(f"Not saved: {result.reason}")

    def _create(inp: CreateNoteInput, ctx: ToolContext) -> ToolResult:
        if not inp.path.lower().endswith(".md"):
            return ToolResult.failure("path must end in .md")
        path = ctx.paths.resolve(inp.path, base=ctx.config.vault_root)
        if path.exists():
            return ToolResult.failure("a note with that name already exists; choose another name")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as fh:  # "x": never overwrite, even in a race
            fh.write(inp.content.rstrip() + "\n")
        index.update_file(path)
        rel = path.relative_to(ctx.config.vault_root).as_posix()
        return ToolResult.success(f"Created {rel}.", path=rel)

    def _append(inp: AppendInput, ctx: ToolContext) -> ToolResult:
        path = ctx.paths.resolve(inp.path, base=ctx.config.vault_root)
        if not path.is_file() or path.suffix.lower() != ".md":
            return ToolResult.failure("note not found")
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n" + inp.text.rstrip() + "\n")
        index.update_file(path)
        return ToolResult.success(f"Appended to {path.relative_to(ctx.config.vault_root).as_posix()}.")

    registry.register(Tool(
        name="search_vault",
        description="Search the user's Obsidian notes. Returns the most relevant sections (not whole notes). "
                    "Use for questions about projects, people, decisions, ideas or anything the user wrote.",
        input_model=SearchInput, handler=_search, risk=RiskLevel.READ_ONLY, log_arguments=True,
    ))
    registry.register(Tool(
        name="list_tasks",
        description="List open tasks (Markdown checkboxes) from the vault, with due dates. "
                    "Use for 'what is pending', 'what do I have today/this week'.",
        input_model=TasksInput, handler=_tasks, risk=RiskLevel.READ_ONLY, log_arguments=True,
    ))
    registry.register(Tool(
        name="remember",
        description="Save something worth remembering about the user to long-term memory (a note in the "
                    "JARVIS folder). Use when the user asks you to remember something, or states a durable "
                    "preference. Never store secrets or passwords.",
        input_model=RememberInput, handler=_remember, risk=RiskLevel.LOW_RISK,
        summarize=lambda i: f"recordar: {i.content}",
    ))
    registry.register(Tool(
        name="create_note",
        description="Create a NEW note in the vault (never overwrites). Use when the user asks to save a "
                    "summary, plan or document as a note.",
        input_model=CreateNoteInput, handler=_create, risk=RiskLevel.REVERSIBLE,
        summarize=lambda i: f"crear nota {i.path}",
    ))
    registry.register(Tool(
        name="append_to_note",
        description="Append text at the end of an existing note. Modifies the user's note, so the user is asked.",
        input_model=AppendInput, handler=_append, risk=RiskLevel.REVERSIBLE,
        summarize=lambda i: f"añadir a {i.path}: {i.text[:80]}",
    ))

    def _add_task(inp: AddTaskInput, ctx: ToolContext) -> ToolResult:
        rel = str(ctx.config.get("tasks.inbox") or f"{memory.memory_dir}/Tareas.md")
        path = ctx.paths.resolve(rel, base=ctx.config.vault_root)
        if inp.due:
            try:
                date.fromisoformat(inp.due)
            except ValueError:
                return ToolResult.failure("due must be a real date YYYY-MM-DD")
        text = " ".join(inp.text.replace("[", "(").replace("]", ")").split())
        line = f"- [ ] {text}" + (f" 📅 {inp.due}" if inp.due else "")
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Tareas\n\nTareas que JARVIS anotó por ti. Puedes editarlas libremente.\n\n",
                            encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        index.update_file(path)
        rel_out = path.relative_to(ctx.config.vault_root).as_posix()
        return ToolResult.success(f"Added to {rel_out}: {line}", path=rel_out)

    def _complete_task(inp: CompleteTaskInput, ctx: ToolContext) -> ToolResult:
        words = [w for w in re.findall(r"\w+", inp.text.lower()) if len(w) > 2]
        rows = index.open_tasks(until=None, include_undated=True, limit=500)
        rows += [r for r in index.query("SELECT path, line, heading, text, due FROM tasks WHERE done=0 "
                                        "AND due IS NOT NULL") if r not in rows]
        matches = [r for r in rows if words and all(w in r["text"].lower() for w in words)]
        if not matches:
            return ToolResult.failure("No open task matches those words. Use list_tasks to see them.")
        if len(matches) > 1:
            options = "; ".join(f"{r['text']} ({r['path']})" for r in matches[:5])
            return ToolResult.failure(f"Several tasks match, ask the user which one: {options}")
        row = matches[0]
        path = ctx.paths.resolve(row["path"], base=ctx.config.vault_root)
        lines = path.read_text(encoding="utf-8").split("\n")
        i = int(row["line"]) - 1
        match = TASK_LINE_RE.match(lines[i]) if 0 <= i < len(lines) else None
        if match is None or row["text"] not in lines[i]:
            index.update_file(path)  # the note changed since it was indexed
            return ToolResult.failure("The note changed; try again.")
        lines[i] = f"{match.group(1)}[x]{match.group(2)} ✅ {date.today().isoformat()}"
        path.write_text("\n".join(lines), encoding="utf-8")
        index.update_file(path)
        return ToolResult.success(f"Marked as done: {row['text']} ({row['path']})")

    registry.register(Tool(
        name="add_task",
        description="Add a to-do to the user's task list (Obsidian checkbox in the JARVIS tasks note). Use it "
                    "whenever the user asks to add, note or remember something they have to DO.",
        input_model=AddTaskInput, handler=_add_task, risk=RiskLevel.LOW_RISK, log_arguments=True,
        summarize=lambda i: f"añadir tarea: {i.text}" + (f" (vence {i.due})" if i.due else ""),
    ))
    registry.register(Tool(
        name="complete_task",
        description="Mark an open task as done (checks its box in whichever note it lives).",
        input_model=CompleteTaskInput, handler=_complete_task, risk=RiskLevel.REVERSIBLE, log_arguments=True,
        summarize=lambda i: f"marcar como hecha: {i.text}",
    ))
