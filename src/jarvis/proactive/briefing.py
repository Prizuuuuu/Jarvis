"""daily_briefing() and daily_review().

Data is collected deterministically from the index, calendar and weather (only what the day needs,
never the whole vault). The LLM only phrases it; if the model is unavailable the deterministic text
is used. Review proposes memories but never saves them on its own.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from jarvis.integrations.calendar_ics import CalendarEvent
from jarvis.providers.llm.base import Message

if TYPE_CHECKING:
    from jarvis.ui.controller import JarvisApp

logger = logging.getLogger("jarvis.briefing")

DUE_MARK = re.compile(r"(?:📅|\bdue::?)\s*\d{4}-\d{2}-\d{2}")


@dataclass
class DayData:
    today: date
    overdue: list[dict[str, Any]] = field(default_factory=list)
    due_today: list[dict[str, Any]] = field(default_factory=list)
    upcoming: list[dict[str, Any]] = field(default_factory=list)
    undated: int = 0
    events: list[CalendarEvent] = field(default_factory=list)
    calendar_configured: bool = False
    weather: dict[str, Any] | None = None
    notes_changed: list[str] = field(default_factory=list)
    memories_today: list[str] = field(default_factory=list)
    unread_emails: list[str] = field(default_factory=list)  # "sender — subject" of recent unread inbox mail
    unread_total: int | None = None


def _task(row: Any) -> dict[str, Any]:
    return {"text": DUE_MARK.sub("", row["text"]).strip(), "due": row["due"], "path": row["path"]}


def collect_day(app: JarvisApp, today: date | None = None) -> DayData:
    today = today or date.today()
    iso = today.isoformat()
    rt = app.rt
    data = DayData(today)
    for row in rt.index.open_tasks(until=today + timedelta(days=3), include_undated=False, limit=60):
        bucket = data.overdue if row["due"] < iso else data.due_today if row["due"] == iso else data.upcoming
        bucket.append(_task(row))
    data.undated = int(rt.index.query("SELECT COUNT(*) FROM tasks WHERE done=0 AND due IS NULL")[0][0])
    calendar = getattr(rt, "calendar", None)
    if calendar is not None and calendar.configured:
        data.calendar_configured = True
        try:
            data.events = calendar.events_on(today)
        except Exception as exc:
            logger.warning("calendar unavailable", extra={"fields": {"error": type(exc).__name__}})
    if app.weather.configured:
        try:
            data.weather = app.weather.current()
        except Exception:
            data.weather = None
    gmail = getattr(rt, "gmail", None)
    if gmail is not None and gmail.configured and app.config.get("gmail.briefing_unread", True):
        try:
            unread = gmail.search("in:inbox is:unread newer_than:2d", limit=5)
            data.unread_total = gmail.unread_count()
            data.unread_emails = [f"{m.sender.split('<')[0].strip() or m.sender} — {m.subject}" for m in unread]
        except Exception as exc:
            logger.warning("gmail unavailable", extra={"fields": {"error": type(exc).__name__}})
    midnight = datetime(today.year, today.month, today.day).timestamp()
    memory_prefix = f"{rt.memory.memory_dir}/"
    for row in rt.index.query("SELECT path, mtime FROM notes WHERE mtime >= ? ORDER BY mtime DESC LIMIT 20",
                              (midnight,)):
        if row["path"].startswith(memory_prefix + "memories/"):
            data.memories_today.append(row["path"])
        elif not row["path"].startswith(memory_prefix):
            data.notes_changed.append(row["path"])
    return data


def _relative(due: str | None, today: date) -> str:
    """Relative dates: small local models misread absolute ones ("vence hoy" for a past date)."""
    if not due:
        return ""
    days = (date.fromisoformat(due) - today).days
    if days < 0:
        return f" (atrasada {-days} día{'s' if days != -1 else ''})"
    if days == 0:
        return " (vence hoy)"
    return " (vence mañana)" if days == 1 else f" (vence en {days} días, el {due})"


def _lines(tasks: list[dict[str, Any]], today: date, with_due: bool = False) -> list[str]:
    return [f"- {t['text']}" + (_relative(t["due"], today) if with_due else "") + f" — {t['path']}" for t in tasks]


def render_briefing(d: DayData) -> str:
    """Deterministic briefing (also the input the LLM rephrases)."""
    out = [f"Buenos días. Hoy es {d.today:%Y-%m-%d}."]
    if d.weather and d.weather.get("configured") and d.weather.get("temperature") is not None:
        w = d.weather
        out.append(f"Clima en {w['place']}: {w['temperature']:.0f}°C, {w['description']}.")
    if d.events:
        out.append("Agenda de hoy:")
        out += [f"- {e.label()}" for e in d.events]
    elif d.calendar_configured:
        out.append("No hay eventos en tu calendario para hoy.")
    if d.overdue:
        out.append(f"Tareas atrasadas ({len(d.overdue)}):")
        out += _lines(d.overdue, d.today, with_due=True)
    if d.due_today:
        out.append(f"Para hoy ({len(d.due_today)}):")
        out += _lines(d.due_today, d.today)
    if d.upcoming:
        out.append(f"Próximos días ({len(d.upcoming)}):")
        out += _lines(d.upcoming, d.today, with_due=True)
    if not (d.overdue or d.due_today):
        out.append("No tienes tareas con fecha para hoy.")
    if d.unread_total is not None:
        out.append(f"Correo: {d.unread_total} sin leer en la bandeja de entrada.")
        if d.unread_emails:
            out.append("Recientes sin leer (últimos 2 días):")
            out += [f"- {line}" for line in d.unread_emails]
    if d.undated:
        out.append(f"Además hay {d.undated} tareas abiertas sin fecha.")
    return "\n".join(line for line in out if line)


def render_review(d: DayData, completed: list[str], proposals: list[dict[str, Any]]) -> str:
    out = [f"# Repaso del día {d.today:%Y-%m-%d}", ""]
    out.append("## Qué hice")
    out += [f"- [x] {c}" for c in completed] or ["- (no detecté tareas completadas hoy)"]
    if d.notes_changed:
        out.append("")
        out.append("Notas que tocaste hoy: " + ", ".join(f"[[{p.removesuffix('.md')}]]" for p in d.notes_changed[:10]))
    out += ["", "## Qué quedó pendiente"]
    out += _lines(d.overdue + d.due_today, d.today, with_due=True) or ["- Nada con fecha de hoy."]
    out += ["", "## Qué aprendí", "- ", "", "## Decisiones que tomé", "- ", ""]
    out.append("## Qué debería recordar JARVIS")
    out.append("Propuestas (no se guardan solas: pídeme «guarda la 1» o márcalas y dímelo):")
    out += [f"- [ ] {p['content']} _(importancia {p['importance']:.2f})_" for p in proposals] or ["- (ninguna)"]
    return "\n".join(out) + "\n"


def _llm_phrase(app: JarvisApp, instruction: str, data_text: str, route: str = "default") -> str | None:
    """One-off model call outside the conversation (does not touch chat history)."""
    try:
        response = app.rt.llm.complete(
            system=app.rt.agent.system_prompt,
            messages=[Message("user", text=f"{instruction}\n\n<datos>\n{data_text}\n</datos>")],
            tools=[], route=route,
        )
        text = response.text.strip()
        return text or None
    except Exception as exc:
        logger.warning("briefing llm failed", extra={"fields": {"error": type(exc).__name__}})
        return None


def daily_briefing(app: JarvisApp, today: date | None = None) -> str:
    data = collect_day(app, today)
    plain = render_briefing(data)
    phrased = _llm_phrase(
        app,
        "Redacta mi briefing de la mañana a partir de estos datos, en 4 a 7 frases habladas, sin listas ni "
        "markdown. Empieza por «Buenos días». Menciona primero lo atrasado y lo de hoy, luego TODOS los eventos "
        "de la agenda con su hora, y si hay correos sin leer, cuántos y de quién son los recientes (sin leer su "
        "contenido). Termina con una recomendación concreta de por dónde empezar. No inventes nada que no esté "
        "en los datos.",
        plain,
    )
    return phrased or plain


def extract_memory_candidates(app: JarvisApp, transcript: list[str]) -> list[dict[str, Any]]:
    """Ask the model for durable facts from today's conversation. Returns proposals only."""
    if not transcript:
        return []
    joined = "\n".join(transcript)[-6000:]
    raw = _llm_phrase(
        app,
        "De esta conversación de hoy, extrae como máximo 5 hechos DURADEROS sobre el usuario (preferencias, "
        "decisiones, datos estables). Nada trivial ni temporal. Responde SOLO con JSON: "
        '[{"content": "frase corta", "importance": 0.0-1.0}]. Si no hay nada, responde [].',
        joined,
        route="fast",  # extraction: cheap/fast model is enough (Haiku with Claude; same local model otherwise)
    )
    if not raw:
        return []
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    try:
        items = json.loads(match.group(0)) if match else []
    except json.JSONDecodeError:
        return []
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and str(item.get("content", "")).strip():
            try:
                importance = max(0.0, min(1.0, float(item.get("importance", 0.5))))
            except (TypeError, ValueError):
                importance = 0.5
            out.append({"content": str(item["content"]).strip()[:300], "importance": importance})
    return out[:5]


def daily_review(app: JarvisApp, morning_open: list[str] | None = None, today: date | None = None) -> tuple[str, str]:
    """Returns (spoken summary, markdown note). Completed = open this morning and no longer open now."""
    data = collect_day(app, today)
    open_now = {f"{r['path']}|{r['text']}" for r in app.rt.index.open_tasks(until=None, include_undated=True,
                                                                          limit=1000)}
    completed = [key.split("|", 1)[1] for key in (morning_open or []) if key not in open_now]
    completed = [DUE_MARK.sub("", c).strip() for c in completed]
    day_transcript = [f"{e.role}: {e.text}" for e in app.transcript
                      if datetime.fromtimestamp(e.ts).date() == data.today]
    proposals = [p for p in extract_memory_candidates(app, day_transcript)
                 if p["importance"] >= app.rt.memory.minimum_importance - 0.15]
    note = render_review(data, completed, proposals)
    pending = len(data.overdue) + len(data.due_today)
    summary = (f"Repaso del día: completaste {len(completed)} tareas y quedan {pending} pendientes con fecha. "
               f"Te propongo {len(proposals)} cosas para recordar.")
    return summary, note


def open_task_keys(app: JarvisApp) -> list[str]:
    return [f"{r['path']}|{r['text']}" for r in app.rt.index.open_tasks(until=None, include_undated=True, limit=1000)]
