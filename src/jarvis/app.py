"""Composition root: wires config, logging, events, tools, permissions, LLM, memory and agent together.

UIs (CLI, desktop, Telegram) call `build_runtime` and never construct components themselves.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from jarvis.config import Config, load_config
from jarvis.core.agent import Agent
from jarvis.core.session import Session
from jarvis.events import Event, EventBus
from jarvis.integrations.calendar_ics import CalendarService
from jarvis.integrations.calendar_script import AppsScriptCalendar
from jarvis.integrations.gmail import GmailService
from jarvis.integrations.google_calendar import GoogleCalendarService
from jarvis.integrations.spotify import SpotifyService
from jarvis.memory.store import MemoryStore
from jarvis.observability import Metrics, Redactor, setup_logging
from jarvis.permissions import PermissionManager
from jarvis.providers.llm.base import LLMProvider
from jarvis.providers.llm.factory import create_llm_provider
from jarvis.retrieval.context import ContextEngine
from jarvis.retrieval.index import VaultIndex
from jarvis.security.credentials import TokenStore, default_token_store
from jarvis.security.paths import PathGuard
from jarvis.tools.base import ToolContext
from jarvis.tools.builtin import register_builtin_tools
from jarvis.tools.calendar_tools import register_calendar_tools
from jarvis.tools.gmail_tools import register_gmail_tools
from jarvis.tools.registry import Confirmer, ToolExecutor, ToolRegistry
from jarvis.tools.spotify_tools import register_spotify_tools
from jarvis.tools.vault_tools import register_vault_tools

event_log = logging.getLogger("jarvis.events")


@dataclass
class Runtime:
    config: Config
    bus: EventBus
    metrics: Metrics
    registry: ToolRegistry
    permissions: PermissionManager
    executor: ToolExecutor
    session: Session
    llm: LLMProvider
    agent: Agent
    index: VaultIndex
    memory: MemoryStore
    context: ContextEngine
    calendar: Any  # CalendarService (iCal, read-only) or GoogleCalendarService (read/write)
    gmail: GmailService
    spotify: SpotifyService

    def close(self) -> None:
        self.index.close()


def build_path_guard(config: Config) -> PathGuard:
    return PathGuard(config.allowed_dirs, denied_top_level=config.get("vault.exclude", []) or [])


def build_index(config: Config) -> VaultIndex:
    return VaultIndex(config.data_dir / "index" / "vault.sqlite", config.vault_root, build_path_guard(config))


def build_memory(config: Config, index: VaultIndex) -> MemoryStore:
    return MemoryStore(
        config.vault_root, str(config.get("vault.memory_dir", "JARVIS")), index,
        minimum_importance=float(config.get("memory.minimum_importance", 0.75)), language=config.language,
    )


def build_runtime(
    config: Config | None = None,
    *,
    llm: LLMProvider | None = None,
    confirmer: Confirmer | None = None,
    overrides: dict[str, Any] | None = None,
    update_index: bool = True,
    token_store: TokenStore | None = None,
) -> Runtime:
    config = config or load_config(overrides=overrides)
    redactor = Redactor(config.secrets.values.values())
    level = "DEBUG" if config.get("logging.debug") else str(config.get("logging.level", "INFO"))
    setup_logging(config.data_dir / "logs", redactor, level)

    bus = EventBus()
    # Every event lands in the structured log; payloads are metadata only, never content.
    bus.subscribe(lambda e: event_log.info(e.type.value, extra={"fields": {"session": e.session_id, **e.data}}))

    index = build_index(config)
    if update_index:
        index.update()  # incremental: unchanged notes cost one stat() each
    memory = build_memory(config, index)
    if config.get("memory.enabled", True) and not memory.is_initialized():
        memory.init()

    registry = ToolRegistry()
    permissions = PermissionManager(
        mode=str(config.get("permissions.mode", "confirm")),
        overrides=config.get("permissions.tools", {}) or {},
    )
    session = Session(bus)
    context = ToolContext(config=config, paths=build_path_guard(config), session_id=session.id)
    executor = ToolExecutor(registry, permissions, context, bus, confirmer, lang=config.language)
    llm = llm or create_llm_provider(config)
    metrics = Metrics()
    calendar = build_calendar(config, token_store)
    engine = ContextEngine(
        index, memory, lang=config.language,
        max_chars=int(config.get("retrieval.max_context_chars", 3000)),
        max_hits=int(config.get("retrieval.max_hits", 4)),
        min_score=float(config.get("retrieval.min_score", 0.5)),
        snippet_chars=int(config.get("retrieval.snippet_chars", 600)),
        calendar=calendar,
    )
    # Tools must all be registered before the Agent snapshots the (frozen) tool list.
    agent_ref: list[Agent] = []
    register_builtin_tools(registry)
    register_vault_tools(
        registry, index, memory,
        lambda: (agent_ref[0].last_user_text, agent_ref[0].untrusted_in_turn) if agent_ref else ("", True),
    )
    if calendar.configured:
        register_calendar_tools(registry, calendar)
    gmail = build_gmail(config)
    if gmail.configured:
        register_gmail_tools(registry, gmail)
    spotify = build_spotify(config, token_store)
    if spotify.configured:
        register_spotify_tools(registry, spotify)
    agent = Agent(config, llm, registry, executor, session, bus, metrics, context_engine=engine)
    agent_ref.append(agent)
    return Runtime(config, bus, metrics, registry, permissions, executor, session, llm, agent, index, memory,
                   engine, calendar, gmail, spotify)


def build_calendar(config: Config, token_store: TokenStore | None = None) -> Any:
    """Calendar backend, in order: Apps Script bridge (read/write, recommended), Google OAuth (read/write),
    iCal feed (read-only). The returned object may be unconfigured."""
    script = build_calendar_script(config)
    if script.configured:
        return script
    if config.secrets.get("GOOGLE_CLIENT_ID"):
        google = build_google_calendar(config, token_store)
        if google.configured:
            return google
    source = config.secrets.get("CALENDAR_ICS_URL") or str(config.get("calendar.ics_path") or "")
    if source and not source.startswith(("http://", "https://", "webcal://")):
        source = str((config.root / source).resolve())
    return CalendarService(source or None)


def build_calendar_script(config: Config) -> AppsScriptCalendar:
    return AppsScriptCalendar(config.secrets.get("GCAL_SCRIPT_URL"), config.secrets.get("GCAL_SCRIPT_SECRET"))


def build_google_calendar(config: Config, token_store: TokenStore | None = None) -> GoogleCalendarService:
    return GoogleCalendarService(
        config.secrets.get("GOOGLE_CLIENT_ID"), config.secrets.get("GOOGLE_CLIENT_SECRET"),
        token_store or default_token_store(), calendar_id=str(config.get("calendar.google_calendar_id", "primary")),
    )


def build_gmail(config: Config) -> GmailService:
    return GmailService(config.secrets.get("GMAIL_ADDRESS"), config.secrets.get("GMAIL_APP_PASSWORD"))


def build_spotify(config: Config, token_store: TokenStore | None = None) -> SpotifyService:
    return SpotifyService(config.secrets.get("SPOTIFY_CLIENT_ID"), token_store or default_token_store(),
                          redirect_port=int(config.get("spotify.redirect_port", 8888)))


def debug_printer(event: Event) -> None:
    print(f"  · {event.type.value} {event.data}")
