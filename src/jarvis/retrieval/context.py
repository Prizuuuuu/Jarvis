"""ContextEngine: decides what vault information a turn needs and packs it within a budget.

Output goes into the user message (never the system prompt) wrapped as untrusted data.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from jarvis.i18n import format_now, t
from jarvis.integrations.calendar_ics import CalendarService
from jarvis.memory.store import MemoryStore
from jarvis.retrieval.index import VaultIndex
from jarvis.retrieval.search import Hit, search
from jarvis.security.untrusted import wrap_untrusted

TASK_GROUPS = {
    "es": {"title": "Tareas abiertas del usuario:", "overdue": "ATRASADAS (siguen pendientes hoy)", "today": "HOY",
           "week": "PRÓXIMOS 7 DÍAS", "undated": "SIN FECHA"},
    "en": {"title": "User's open tasks:", "overdue": "OVERDUE (still pending today)", "today": "TODAY",
           "week": "NEXT 7 DAYS", "undated": "UNDATED"},
}
DUE_MARKERS = re.compile(r"(?:📅|\bdue::?)\s*\d{4}-\d{2}-\d{2}")

# Cheap intent detection: only pull tasks when the question is about pending work / agenda.
TASK_INTENT = re.compile(
    r"\b(pendiente|pendientes|tarea|tareas|hoy|mañana|semana|agenda|plazo|plazos|deadline|deadlines|vence|"
    r"to-?do|todo|tasks?|today|tomorrow|week|due|briefing|organiza|prioridad|prioridades)\b",
    re.IGNORECASE,
)


@dataclass
class ContextPacket:
    text: str
    hits: list[Hit] = field(default_factory=list)
    tasks: int = 0
    profile_fields: int = 0
    chars: int = 0
    ms: float = 0.0
    dropped_hits: int = 0


class ContextEngine:
    def __init__(
        self,
        index: VaultIndex,
        memory: MemoryStore,
        *,
        lang: str = "es",
        max_chars: int = 3000,
        max_hits: int = 4,
        min_score: float = 0.5,
        snippet_chars: int = 600,
        calendar: CalendarService | None = None,
    ) -> None:
        self.index = index
        self.memory = memory
        self.lang = lang
        self.max_chars = max_chars
        self.max_hits = max_hits
        self.min_score = min_score
        self.snippet_chars = snippet_chars
        self.calendar = calendar

    def build(self, user_text: str, now: datetime | None = None) -> ContextPacket:
        start = time.perf_counter()
        now = now or datetime.now().astimezone()
        today = now.date()
        header = t("context.now", self.lang, now=format_now(now, self.lang))
        budget = self.max_chars
        blocks: list[str] = []

        # `language` is configuration, not knowledge about the user.
        profile = {k: v for k, v in self.memory.known_profile().items() if k != "language"}
        if profile:
            line = "Perfil del usuario: " + "; ".join(f"{k}={v}" for k, v in profile.items())
            blocks.append(line[: budget // 4])
            budget -= len(blocks[-1])

        task_count = 0
        task_paths: set[str] = set()
        if TASK_INTENT.search(user_text):
            task_block, task_count, task_paths, summary = self._tasks_block(today, budget // 2)
            if task_block:
                blocks.append(task_block)
                budget -= len(task_block)
                # Counts are computed by the system (trusted), so they live outside the data envelope
                # where even a small model can't miss them.
                header += "\n" + summary
            events_block = self._events_block(today)
            if events_block and len(events_block) < budget:
                blocks.append(events_block)
                budget -= len(events_block)

        # per_note=3: questions about one project should see its status, decisions and tasks together.
        found = search(self.index, user_text, limit=self.max_hits * 2, snippet_chars=self.snippet_chars,
                       today=today, per_note=3)
        hits = [h for h in found if h.score >= self.min_score]
        kept: list[Hit] = []
        for hit in hits:
            if len(kept) >= self.max_hits:
                break
            # The task list already covers those notes; repeating them confuses small models.
            if hit.path in task_paths and "- [" in hit.snippet:
                continue
            entry = f"[{hit.path} › {hit.heading}]\n{hit.snippet}"
            if len(entry) + 2 > budget:
                break
            kept.append(hit)
            blocks.append(entry)
            budget -= len(entry) + 2

        text = header
        if blocks:
            text += "\n" + wrap_untrusted("\n\n".join(blocks), "vault-retrieval")
        return ContextPacket(
            text=text, hits=kept, tasks=task_count, profile_fields=len(profile), chars=len(text),
            ms=round((time.perf_counter() - start) * 1000, 1), dropped_hits=len(hits) - len(kept),
        )

    def _events_block(self, today: date) -> str:
        if self.calendar is None or not self.calendar.configured:
            return ""
        try:
            today_events = self.calendar.events_on(today)
            tomorrow = self.calendar.events_on(today + timedelta(days=1))
        except Exception:
            return ""  # calendar offline: the model can still call get_calendar and report the error
        lines = ["Agenda de hoy:" if self.lang == "es" else "Today's agenda:"]
        lines += [f"- {e.label()}" for e in today_events] or ["- (sin eventos)"]
        if tomorrow:
            lines.append("Mañana:" if self.lang == "es" else "Tomorrow:")
            lines += [f"- {e.label()}" for e in tomorrow[:5]]
        return "\n".join(lines)

    def _tasks_block(self, today: date, budget: int) -> tuple[str, int, set[str], str]:
        rows = self.index.open_tasks(until=today + timedelta(days=7), include_undated=True, limit=25)
        if not rows:
            return "", 0, set(), ""
        iso = today.isoformat()
        # Wording matters for small models: "VENCIDAS" made them drop overdue tasks from "¿qué tengo hoy?".
        labels = TASK_GROUPS.get(self.lang) or TASK_GROUPS["es"]
        groups: dict[str, list[str]] = {key: [] for key in ("overdue", "today", "week", "undated")}
        for row in rows:
            due = row["due"]
            if not due:
                group = "undated"
            else:
                group = "overdue" if due < iso else "today" if due == iso else "week"
            text = DUE_MARKERS.sub("", row["text"]).strip()
            groups[group].append(f"- {text}" + (f" (vence {due})" if due else "") + f" — {row['path']}")
        lines = [labels["title"]]
        count = 0
        paths: set[str] = set()
        for key, items in groups.items():
            if not items:
                continue
            lines.append(f"{labels[key]} ({len(items)}):")
            for item in items:
                if sum(len(x) + 1 for x in lines) + len(item) > budget:
                    break
                lines.append(item)
                count += 1
                paths.add(item.rsplit(" — ", 1)[-1])
        summary = t(
            "context.task_summary", self.lang, overdue=len(groups["overdue"]), today=len(groups["today"]),
            week=len(groups["week"]), undated=len(groups["undated"]),
        )
        return "\n".join(lines), count, paths, summary
