"""`jarvis` command line. The CLI is the reference UI until the desktop app exists."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from typing import Any

import yaml

from jarvis.app import Runtime, build_runtime, debug_printer
from jarvis.config import SECRET_ENV_VARS, Config, load_config
from jarvis.errors import JarvisError
from jarvis.i18n import t
from jarvis.retrieval.search import Hit, query_terms, search
from jarvis.tools.base import Tool

logger = logging.getLogger("jarvis.cli")


def _console_confirmer(lang: str) -> Any:
    yes = set(t("confirm.yes", lang).split(","))

    def confirm(tool: Tool, _parsed: Any, summary: str) -> bool:
        if not sys.stdin.isatty():
            return False
        answer = input(t("confirm.prompt", lang, tool=tool.name, risk=tool.risk.value, summary=summary))
        return answer.strip().lower() in yes

    return confirm


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if args.provider:
        out.setdefault("llm", {})["provider"] = args.provider
    if args.lang:
        out.setdefault("assistant", {})["language"] = args.lang
    if args.debug:
        out.setdefault("logging", {})["debug"] = True
    return out


def _runtime(args: argparse.Namespace) -> Runtime:
    config = load_config(overrides=_overrides(args))
    rt = build_runtime(config, confirmer=_console_confirmer(config.language))
    if args.debug:
        rt.bus.subscribe(debug_printer)
    return rt


def _say(rt: Runtime, text: str) -> int:
    try:
        reply = rt.agent.run(text)
    except JarvisError as exc:
        logger.warning("turn failed", extra={"fields": {"code": exc.code, "detail": exc.detail}})
        missing = "ANTHROPIC_API_KEY" if rt.llm.name == "anthropic" else exc.detail
        print(t(exc.code, rt.config.language, what=f"LLM ({rt.llm.name})", missing=missing))
        return 1
    except Exception:
        logger.exception("unexpected error")
        print(t("error.unexpected", rt.config.language))
        return 1
    print(f"\n{rt.config.get('assistant.name', 'JARVIS')}: {reply.text}\n")
    if rt.config.get("logging.debug"):
        print(f"  tools={reply.tools_used} usage={reply.usage} metrics={rt.metrics.summary()}")
    return 0


def cmd_chat(args: argparse.Namespace) -> int:
    rt = _runtime(args)
    lang = rt.config.language
    exits = set(t("cli.exit_words", lang).split(","))
    print(t("cli.chat_banner", lang))
    while True:
        try:
            text = input("Tú: " if lang == "es" else "You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text.lower() in exits:
            return 0
        _say(rt, text)


def cmd_ask(args: argparse.Namespace) -> int:
    return _say(_runtime(args), " ".join(args.text))


def health_checks(config: Config, rt: Runtime | None = None) -> list[tuple[str, str, str]]:
    """Return (status, component, detail) with status in ok|warn|fail. No network calls."""
    checks: list[tuple[str, str, str]] = [("ok", "Config", str(config.root / "config"))]
    vault = config.vault_root
    if vault.is_dir() and (vault / ".obsidian").is_dir():
        checks.append(("ok", "Obsidian vault", str(vault)))
    else:
        checks.append(("fail", "Obsidian vault", f"no .obsidian in {vault}"))
    try:
        config.data_dir.mkdir(parents=True, exist_ok=True)
        probe = config.data_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        checks.append(("ok", "Data dir", str(config.data_dir)))
    except OSError as exc:
        checks.append(("fail", "Data dir", str(exc)))
    if rt is not None:
        ok, detail = rt.llm.health()
        checks.append(("ok" if ok else "warn", f"LLM ({rt.llm.name})", detail))
        checks.append(("ok", "Permissions", f"mode={rt.permissions.mode.value}, tools={len(rt.registry.all())}"))
        counts = rt.index.counts()
        summary = f"{counts['notes']} notas, {counts['sections']} secciones, {counts['tasks']} tareas"
        checks.append(("ok", "Index", summary))
        mem = rt.memory
        if mem.is_initialized():
            checks.append(("ok", "Memory", f"{mem.memory_dir}/ ({len(mem.list())} recuerdos)"))
        else:
            checks.append(("warn", "Memory", f"{mem.memory_dir}/ no inicializada (jarvis memory init)"))
    checks.extend(voice_checks(config))
    checks.extend(integration_checks(config))
    return checks


def integration_checks(config: Config) -> list[tuple[str, str, str]]:
    """Optional integrations. Missing ones are warnings with the exact step to enable them."""
    from jarvis.app import build_calendar, build_gmail, build_spotify

    checks: list[tuple[str, str, str]] = []
    try:
        calendar = build_calendar(config)
        via = "Apps Script" if type(calendar).__name__ == "AppsScriptCalendar" else "OAuth"
        if calendar.configured and hasattr(calendar, "create_event"):
            detail = f"Google Calendar vía {via} (leer y crear; prueba: `jarvis google test`)"
            checks.append(("ok", "Calendario", detail))
        elif config.secrets.is_set("GCAL_SCRIPT_SECRET"):
            checks.append(("warn", "Calendario", "falta GCAL_SCRIPT_URL: termina `jarvis google script`"))
        elif config.secrets.is_set("GOOGLE_CLIENT_ID"):
            checks.append(("warn", "Calendario", "cliente de Google listo: ejecuta `jarvis google auth`"))
        elif calendar.configured:
            checks.append(("ok", "Calendario", "feed iCal configurado (solo lectura)"))
        else:
            checks.append(("warn", "Calendario", "opcional: ejecuta `jarvis google script` (ver README)"))
    except Exception as exc:
        checks.append(("warn", "Calendario", f"no disponible ({type(exc).__name__})"))
    gmail = build_gmail(config)
    checks.append(("ok", "Gmail", "configurado (prueba: `jarvis gmail test`)") if gmail.configured
                  else ("warn", "Gmail", "opcional: GMAIL_ADDRESS y GMAIL_APP_PASSWORD en .env"))
    try:
        spotify = build_spotify(config)
        if spotify.configured:
            checks.append(("ok", "Spotify", "vinculado (Premium)"))
        elif spotify.has_client:
            checks.append(("warn", "Spotify", "cliente listo: ejecuta `jarvis spotify auth`"))
        else:
            checks.append(("warn", "Spotify", "opcional: SPOTIFY_CLIENT_ID en .env (ver README)"))
    except Exception as exc:
        checks.append(("warn", "Spotify", f"no disponible ({type(exc).__name__})"))
    city = config.get("weather.city") or (config.get("weather.latitude") and "coordenadas")
    checks.append(("ok", "Clima", f"Open-Meteo · {city}") if city
                  else ("warn", "Clima", "opcional: define weather.city en config/local.yaml"))
    token = config.secrets.is_set("TELEGRAM_BOT_TOKEN")
    chat = config.get("telegram.chat_id")
    if token and chat:
        checks.append(("ok", "Telegram", "vinculado: avisos y chat desde el teléfono"))
    elif token:
        checks.append(("warn", "Telegram", "token listo: ejecuta `jarvis telegram pair`"))
    else:
        checks.append(("warn", "Telegram", "opcional: TELEGRAM_BOT_TOKEN en .env (bot de @BotFather)"))
    checks.append(("warn", "Llamadas", "no implementado (requiere un servicio de pago como Twilio)"))
    return checks


def voice_checks(config: Config) -> list[tuple[str, str, str]]:
    from jarvis.voice.factory import create_stt, create_tts

    checks: list[tuple[str, str, str]] = []
    try:
        ok, detail = create_stt(config).health()
        checks.append(("ok" if ok else "warn", "STT (voz→texto)", detail))
    except JarvisError as exc:
        checks.append(("warn", "STT (voz→texto)", exc.detail))
    try:
        tts = create_tts(config)
        ok, detail = tts.health() if tts else (False, "desactivado")
        checks.append(("ok" if ok else "warn", "TTS (texto→voz)", detail))
    except JarvisError as exc:
        checks.append(("warn", "TTS (texto→voz)", exc.detail))
    try:
        import sounddevice as sd

        mic = sd.query_devices(kind="input")["name"]
        out = sd.query_devices(kind="output")["name"]
        checks.append(("ok", "Audio", f"mic: {mic} · salida: {out}"))
    except Exception as exc:
        checks.append(("warn", "Audio", f"sin dispositivos de audio ({type(exc).__name__})"))
    return checks


def cmd_health(args: argparse.Namespace) -> int:
    rt = _runtime(args)
    lang = rt.config.language
    checks = health_checks(rt.config, rt)
    for status, name, detail in checks:
        print(f"{t('health.' + status, lang)} {name:<18} {detail}")
    return 1 if any(s == "fail" for s, _, _ in checks) else 0


def cmd_config(args: argparse.Namespace) -> int:
    config = load_config(overrides=_overrides(args))
    print(yaml.safe_dump(config.raw, allow_unicode=True, sort_keys=False).rstrip())
    print("\n# secrets (.env / environment)")
    for name in SECRET_ENV_VARS:
        print(f"{name} = {'********configured********' if config.secrets.is_set(name) else '(not set)'}")
    return 0


def cmd_tools(args: argparse.Namespace) -> int:
    rt = _runtime(args)
    print(f"{'tool':<20} {'risk':<22} {'permission':<14} description")
    for tool in rt.registry.all():
        decision = rt.permissions.decide(tool).value
        print(f"{tool.name:<20} {tool.risk.value:<22} {decision:<14} {tool.description[:70]}")
    return 0


def cmd_not_implemented(feature: str, phase: str) -> Any:
    def run(args: argparse.Namespace) -> int:
        lang = load_config(overrides=_overrides(args)).language
        print(t("cli.not_implemented", lang, feature=feature, phase=phase))
        return 2

    return run


def _offline_runtime(args: argparse.Namespace, update_index: bool = True) -> Runtime:
    """Runtime for inspection commands: never contacts an LLM."""
    overrides = _overrides(args)
    overrides.setdefault("llm", {})["provider"] = "scripted"
    return build_runtime(load_config(overrides=overrides), update_index=update_index)


def _print_hits(hits: list[Hit], explain: bool) -> None:
    if not hits:
        print("(sin resultados)")
    for i, hit in enumerate(hits, 1):
        print(f"{i}. {hit.path} › {hit.heading}   score={hit.score}")
        if explain:
            print(f"   razones: {hit.reasons}")
        snippet = " ".join(hit.snippet.split())
        print(f"   {snippet[:240]}{'…' if len(snippet) > 240 else ''}")


def cmd_index(args: argparse.Namespace) -> int:
    rt = _offline_runtime(args, update_index=False)
    stats = rt.index.rebuild() if args.rebuild else rt.index.update()
    print(f"{'Reconstruido' if args.rebuild else 'Actualizado'} en {stats.ms} ms — nuevas: {stats.added}, "
          f"modificadas: {stats.updated}, eliminadas: {stats.removed}, sin cambios: {stats.unchanged}")
    counts = rt.index.counts()
    print(f"Total: {counts['notes']} notas, {counts['sections']} secciones, {counts['tasks']} tareas")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    rt = _offline_runtime(args)
    hits = search(rt.index, " ".join(args.query), limit=args.limit, tag=args.tag, folder=args.folder)
    _print_hits(hits, args.explain)
    return 0


def cmd_tasks(args: argparse.Namespace) -> int:
    rt = _offline_runtime(args)
    result = rt.executor.execute("list_tasks", {"scope": args.scope, "limit": args.limit})
    data = result.content if result.ok else result.error
    lines = (data or "").splitlines()
    print("\n".join(line for line in lines if not line.startswith(("<untrusted", "</untrusted"))))
    return 0


def cmd_memory(args: argparse.Namespace) -> int:
    rt = _offline_runtime(args, update_index=args.action != "rebuild")
    mem = rt.memory
    if args.action == "init":
        created = mem.init()
        print("Creado: " + ", ".join(created) if created else f"{mem.memory_dir}/ ya estaba inicializada.")
    elif args.action == "list":
        items = mem.list()
        if not items:
            print("(no hay recuerdos guardados todavía)")
        for item in items:
            exp = f"  expira {item['expires']}" if item["expires"] else ""
            print(f"- {item['path']}  importancia={item['importance']}{exp}")
    elif args.action == "search":
        if not args.text:
            print("uso: jarvis memory search <texto>")
            return 2
        hits = search(rt.index, " ".join(args.text), note_type="memory", limit=10)
        _print_hits(hits, explain=False)
    elif args.action == "explain":
        if not args.text:
            print("uso: jarvis memory explain <ruta de la nota>")
            return 2
        rows = rt.index.query("SELECT path, frontmatter, title FROM notes WHERE path = ?", (" ".join(args.text),))
        if not rows:
            print("No encontrada en el índice.")
            return 1
        fm = json.loads(rows[0]["frontmatter"])
        print(rows[0]["path"])
        print(yaml.safe_dump(fm, allow_unicode=True, sort_keys=False).rstrip())
    elif args.action == "rebuild":
        stats = rt.index.rebuild()
        print(f"Índice reconstruido desde la Vault en {stats.ms} ms ({stats.added} notas). "
              "Los recuerdos son notas Markdown: no se pierde nada.")
    return 0


def cmd_debug(args: argparse.Namespace) -> int:
    if args.what == "retrieval":
        rt = _offline_runtime(args)
        query = " ".join(args.text)
        print(f"Query: {query}")
        print(f"Términos: {query_terms(query)}")
        print("\nCandidatos:")
        _print_hits(search(rt.index, query, limit=8), explain=True)
        packet = rt.context.build(query)
        print(f"\nSeleccionados: {len(packet.hits)} secciones, {packet.tasks} tareas, "
              f"{packet.profile_fields} campos de perfil, {packet.chars} caracteres, {packet.ms} ms "
              f"(descartados por umbral/presupuesto: {packet.dropped_hits})")
        print("\nContexto final enviado al modelo:")
        print("-" * 60)
        print(packet.text)
        print("-" * 60)
        return 0
    if args.what == "tools":
        return cmd_tools(args)
    if args.what == "memory":
        args.action, args.text = "list", []
        return cmd_memory(args)
    from jarvis.cli_voice import cmd_debug_voice

    return cmd_debug_voice(_offline_runtime(args), args)


def cmd_voice(args: argparse.Namespace) -> int:
    from jarvis.cli_voice import run_voice

    return run_voice(_runtime(args), hands_free=args.hands_free)


def cmd_say_text(args: argparse.Namespace) -> int:
    from jarvis.cli_voice import cmd_say

    return cmd_say(_offline_runtime(args), " ".join(args.text))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis", description="JARVIS — personal AI operating system")
    parser.add_argument("--provider", choices=["ollama", "anthropic", "scripted"], help="override llm.provider")
    parser.add_argument("--lang", choices=["es", "en"], help="override assistant.language")
    parser.add_argument("--debug", action="store_true", help="print events and metrics")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("chat", help="interactive conversation").set_defaults(func=cmd_chat)
    ask = sub.add_parser("ask", help="one-shot question")
    ask.add_argument("text", nargs="+")
    ask.set_defaults(func=cmd_ask)
    sub.add_parser("health", help="check configuration and providers").set_defaults(func=cmd_health)
    sub.add_parser("config", help="show effective configuration (secrets masked)").set_defaults(func=cmd_config)
    sub.add_parser("tools", help="list tools, risk and permission").set_defaults(func=cmd_tools)

    p = sub.add_parser("index", help="update the vault index (incremental)")
    p.add_argument("--rebuild", action="store_true", help="drop and rebuild from the vault")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("search", help="search the vault")
    p.add_argument("query", nargs="+")
    p.add_argument("--tag")
    p.add_argument("--folder")
    p.add_argument("--limit", type=int, default=8)
    p.add_argument("--explain", action="store_true", help="show score breakdown")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("tasks", help="list open tasks from the vault")
    p.add_argument("--scope", choices=["today", "overdue", "week", "all_open"], default="today")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_tasks)

    p = sub.add_parser("memory", help="inspect JARVIS memory")
    p.add_argument("action", choices=["list", "search", "explain", "rebuild", "init"])
    p.add_argument("text", nargs="*")
    p.set_defaults(func=cmd_memory)

    p = sub.add_parser("debug", help="developer diagnostics")
    p.add_argument("what", choices=["retrieval", "memory", "tools", "voice"])
    p.add_argument("text", nargs="*")
    p.set_defaults(func=cmd_debug)

    p = sub.add_parser("voice", help="talk to JARVIS (push-to-talk with Enter, or --hands-free)")
    p.add_argument("--hands-free", action="store_true", help="detect speech automatically")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("say", help="speak a text with the configured voice")
    p.add_argument("text", nargs="+")
    p.set_defaults(func=cmd_say_text)

    from jarvis import cli_app

    def bind(fn: Any) -> Any:
        return lambda args: fn(args, _overrides(args))

    p = sub.add_parser("app", help="desktop app: HUD window, tray icon, hotkey, proactive assistant")
    p.add_argument("--no-window", action="store_true", help="start in the tray without opening the window")
    p.set_defaults(func=bind(cli_app.cmd_app))

    p = sub.add_parser("briefing", help="generate today's briefing now")
    p.add_argument("--speak", action="store_true")
    p.set_defaults(func=bind(cli_app.cmd_briefing))

    p = sub.add_parser("review", help="evening review: what was done, what is pending, memory proposals")
    p.add_argument("--save", action="store_true", help="also write JARVIS/reviews/<today>.md")
    p.set_defaults(func=bind(cli_app.cmd_review))

    p = sub.add_parser("telegram", help="phone notifications via Telegram")
    p.add_argument("action", choices=["pair", "test"])
    p.set_defaults(func=bind(cli_app.cmd_telegram))

    p = sub.add_parser("google", help="Google Calendar: script (recommended setup), test, auth/logout (OAuth)")
    p.add_argument("action", choices=["script", "test", "auth", "logout"])
    p.set_defaults(func=bind(cli_app.cmd_google))

    p = sub.add_parser("spotify", help="Spotify Premium: auth (link), test, logout")
    p.add_argument("action", choices=["auth", "test", "logout"])
    p.set_defaults(func=bind(cli_app.cmd_spotify))

    p = sub.add_parser("gmail", help="Gmail: test the connection")
    p.add_argument("action", choices=["test"])
    p.set_defaults(func=bind(cli_app.cmd_gmail))

    p = sub.add_parser("llm", help="language model: test (one tiny request) or usage (Claude spend)")
    p.add_argument("action", choices=["test", "usage"])
    p.set_defaults(func=bind(cli_app.cmd_llm))

    p = sub.add_parser("install-shortcuts", help="create Desktop/Start Menu shortcuts (Windows)")
    p.add_argument("--startup", action="store_true", help="also start JARVIS with Windows (in the tray)")
    p.add_argument("--remove", action="store_true")
    p.set_defaults(func=bind(cli_app.cmd_install_shortcuts))
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["chat", *(argv or [])])
    try:
        return int(args.func(args))
    except JarvisError as exc:
        print(t(exc.code, "es"))
        return 1
    except KeyboardInterrupt:
        print()
        return 130
    except Exception as exc:
        # Users never see stack traces; developers find them in .jarvis/logs/jarvis.jsonl.
        logger.exception("cli command failed", extra={"fields": {"command": getattr(args, "command", "")}})
        print(f"{t('error.unexpected', 'es')} ({type(exc).__name__} en `jarvis {getattr(args, 'command', '')}`; "
              "detalles en .jarvis/logs/jarvis.jsonl)")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
