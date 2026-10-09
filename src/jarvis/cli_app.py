"""CLI commands for the desktop app, proactive features, Telegram pairing and Windows shortcuts."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from jarvis.config import Config, load_config


def cmd_app(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    from jarvis.ui.desktop import run_desktop

    return run_desktop(load_config(overrides=overrides), open_ui=not args.no_window)


def _app(overrides: dict[str, Any]) -> Any:
    from jarvis.ui.controller import JarvisApp

    return JarvisApp(load_config(overrides=overrides))


def cmd_briefing(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    from jarvis.proactive.briefing import daily_briefing

    app = _app(overrides)
    try:
        text = daily_briefing(app)
        print(text)
        if args.speak:
            va = app.voice()
            if va is not None:
                va.say(text)
    finally:
        app.close()
    return 0


def cmd_review(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    from jarvis.proactive.briefing import daily_review

    app = _app(overrides)
    try:
        summary, note = daily_review(app)
        print(note)
        print(summary)
        if args.save:
            from jarvis.proactive.service import ProactiveEngine

            path = ProactiveEngine(app)._save_note("reviews", __import__("datetime").date.today(), note)
            print(f"Guardado en {path}")
    finally:
        app.close()
    return 0


def _write_local_config(config: Config, updates: dict[str, Any]) -> Path:
    """Merge `updates` into config/local.yaml (git-ignored), preserving what the user already has."""
    from jarvis.config import deep_merge

    path = config.root / "config" / "local.yaml"
    current: dict[str, Any] = {}
    if path.is_file():
        current = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    path.write_text(yaml.safe_dump(deep_merge(current, updates), allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    return path


def cmd_telegram(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    from jarvis.errors import ProviderError
    from jarvis.integrations.telegram import TelegramClient, pair

    config = load_config(overrides=overrides)
    token = config.secrets.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Falta TELEGRAM_BOT_TOKEN en .env. Crea un bot con @BotFather en Telegram y pega el token.")
        return 1
    client = TelegramClient(token)
    try:
        me = client.call("getMe")
    except ProviderError as exc:
        print(f"Telegram rechazó el token o no hay conexión ({exc.detail}).")
        return 1
    if args.action == "pair":
        def show(code: str) -> None:
            print(f"Abre Telegram, busca a @{me.get('username')} y envíale este código: {code}")
            print("(esperando hasta 5 minutos…)")

        chat_id = pair(client, on_code=show)
        if chat_id is None:
            print("No recibí el código a tiempo. Vuelve a intentarlo.")
            return 1
        path = _write_local_config(config, {"telegram": {"chat_id": chat_id}})
        print(f"Vinculado. chat_id guardado en {path.relative_to(config.root)} (no se sube a git).")
        return 0
    chat_id = config.get("telegram.chat_id")
    if not chat_id:
        print("Aún no está vinculado: ejecuta `jarvis telegram pair`.")
        return 1
    client.send_message(int(chat_id), "👋 Prueba de JARVIS: las notificaciones llegan a tu teléfono.")
    print("Mensaje de prueba enviado.")
    return 0


def cmd_google(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    from jarvis.app import build_calendar_script, build_google_calendar
    from jarvis.errors import JarvisError
    from jarvis.integrations.google_calendar import TOKEN_NAME

    config = load_config(overrides=overrides)
    if args.action == "script":
        return _setup_calendar_script(config)
    script = build_calendar_script(config)
    if args.action == "test" and script.configured:
        try:
            info = script.ping()
            print(f"✓ Conectado a «{info.get('calendar')}» ({info.get('timeZone')}) vía Apps Script.")
            events = script.events_on(__import__("datetime").date.today())
            print(f"Eventos de hoy: {len(events)}")
            for e in events:
                print(f"  - {e.label()}")
        except JarvisError as exc:
            print(f"No se pudo: {exc.detail}")
            return 1
        return 0
    cal = build_google_calendar(config)
    if args.action == "logout":
        cal.store.delete(TOKEN_NAME)
        print("Desvinculado: token de Google eliminado del Administrador de credenciales.")
        return 0
    if not cal.has_client:
        print("Faltan GOOGLE_CLIENT_ID y GOOGLE_CLIENT_SECRET en .env (ver README → Google Calendar).")
        return 1
    try:
        if args.action == "auth":
            print("Se abrirá el navegador para autorizar a JARVIS en tu Google Calendar…")
            cal.authorize()
            print("✓ Google Calendar vinculado.")
        events = cal.events_on(__import__("datetime").date.today())
        print(f"Eventos de hoy: {len(events)}")
        for e in events:
            print(f"  - {e.label()}")
    except JarvisError as exc:
        print(f"No se pudo: {exc.detail}")
        return 1
    return 0


SCRIPT_STEPS = """
Código copiado al portapapeles (también está en {path}).

1. En el navegador que se abrió (script.google.com), con tu cuenta de Google:
   borra todo lo que haya en el editor, pega con Ctrl+V y guarda con Ctrl+S.
   Nombre del proyecto (arriba a la izquierda): JARVIS.
2. Arriba, en el desplegable de funciones, elige «testJarvis» y pulsa ▶ Ejecutar.
   Pedirá permisos: Revisar permisos → tu cuenta → «Configuración avanzada» → «Ir a JARVIS (no seguro)»
   → Permitir. (Es tu propio script; el aviso sale porque Google no lo ha revisado.)
3. Implementar → Nueva implementación → ⚙ tipo «Aplicación web»:
     · Ejecutar como: Yo
     · Quién tiene acceso: Cualquier usuario
   → Implementar → copia la «URL de la aplicación web» (termina en /exec).
4. Pégala aquí abajo.
"""


def _setup_calendar_script(config: Config) -> int:
    import webbrowser

    from jarvis.config import set_env_value
    from jarvis.errors import JarvisError
    from jarvis.integrations.calendar_script import AppsScriptCalendar, new_secret, script_source

    env_path = config.root / ".env"
    secret = config.secrets.get("GCAL_SCRIPT_SECRET")
    if not secret:
        secret = new_secret()
        set_env_value(env_path, "GCAL_SCRIPT_SECRET", secret)
    # The code embeds the secret: it goes to the git-ignored data dir and the clipboard, never to stdout.
    code_path = config.data_dir / "google-apps-script.gs"
    code_path.parent.mkdir(parents=True, exist_ok=True)
    code_path.write_text(script_source(secret), encoding="utf-8")
    if sys.platform == "win32":
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",  # noqa: S607
             "Get-Content -Raw -Encoding UTF8 -Path $env:JARVIS_GS | Set-Clipboard"],
            env={**os.environ, "JARVIS_GS": str(code_path)}, check=False, capture_output=True,
        )
    webbrowser.open("https://script.google.com/home/projects/create")
    print(SCRIPT_STEPS.format(path=code_path.relative_to(config.root)))
    try:
        url = input("URL de la aplicación web (o Enter para hacerlo luego): ").strip()
    except EOFError:
        url = ""
    if not url:
        print("Cuando la tengas: añade GCAL_SCRIPT_URL=<url> en .env y ejecuta `jarvis google test`.")
        return 0
    if not (url.startswith("https://script.google.com/") and url.rstrip("/").endswith("/exec")):
        print("Esa no parece la URL correcta (debe empezar por https://script.google.com/ y terminar en /exec).")
        return 1
    set_env_value(env_path, "GCAL_SCRIPT_URL", url)
    try:
        info = AppsScriptCalendar(url, secret).ping()
    except JarvisError as exc:
        print(f"Guardada, pero la prueba falló: {exc.detail}")
        print("Revisa que la implementación sea «Aplicación web», «Yo» y «Cualquier usuario».")
        return 1
    print(f"✓ Google Calendar conectado: «{info.get('calendar')}» ({info.get('timeZone')}). "
          "Reinicia JARVIS para que lo use.")
    return 0


def cmd_spotify(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    from jarvis.app import build_spotify
    from jarvis.errors import JarvisError
    from jarvis.integrations.spotify import TOKEN_NAME

    config = load_config(overrides=overrides)
    sp = build_spotify(config)
    if args.action == "logout":
        sp.store.delete(TOKEN_NAME)
        print("Desvinculado: token de Spotify eliminado.")
        return 0
    if not sp.has_client:
        print("Falta SPOTIFY_CLIENT_ID en .env (ver README → Spotify).")
        return 1
    try:
        if args.action == "auth":
            print("Se abrirá el navegador para autorizar a JARVIS en tu cuenta de Spotify…")
            sp.authorize()
            print("✓ Spotify vinculado.")
        now = sp.now_playing()
        print(f"Sonando ahora: {now['title']} — {now['artist']}" if now else "No hay nada sonando ahora mismo.")
    except JarvisError as exc:
        print(f"No se pudo: {exc.detail}")
        return 1
    return 0


def cmd_gmail(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    from jarvis.app import build_gmail
    from jarvis.errors import JarvisError

    gmail = build_gmail(load_config(overrides=overrides))
    if not gmail.configured:
        print("Faltan GMAIL_ADDRESS y GMAIL_APP_PASSWORD en .env (ver README → Gmail).")
        return 1
    try:
        print(f"✓ Conectado. No leídos en la bandeja: {gmail.unread_count()}")
        for m in gmail.search("in:inbox", limit=3):
            print(f"  - {m.date} · {m.sender[:40]} · {m.subject[:60]}")
    except JarvisError as exc:
        print(f"No se pudo: {exc.detail}")
        return 1
    return 0


def cmd_llm(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    """`jarvis llm test` sends one tiny request; `jarvis llm usage` shows spend (Claude)."""
    import time

    from jarvis.errors import JarvisError
    from jarvis.providers.llm.base import Message
    from jarvis.providers.llm.factory import create_llm_provider

    config = load_config(overrides=overrides)
    llm = create_llm_provider(config)
    print(f"Proveedor: {llm.name} · {llm.health()[1]}")
    if args.action == "usage":
        ledger = getattr(llm, "ledger", None)
        if ledger is None:
            print("El proveedor actual es local: coste 0.")
            return 0
        days = sorted(ledger.data.get("days", {}).items())[-7:]
        for day, v in days:
            print(f"  {day}: ${v['usd']:.3f} · {v['calls']} llamadas · {v['input']:,} tokens entrada · "
                  f"{v['output']:,} salida")
        return 0
    try:
        start = time.perf_counter()
        r = llm.complete(system="Responde en una sola frase corta, en español.",
                         messages=[Message("user", text="Di hola y qué modelo eres.")], tools=[])
        print(f"✓ {r.model} respondió en {time.perf_counter() - start:.1f} s: {r.text}")
        print(f"  tokens: entrada {r.usage.input_tokens}, salida {r.usage.output_tokens}")
    except JarvisError as exc:
        print(f"No se pudo: {exc.detail}")
        return 1
    return 0


def _shortcut_targets(config: Config) -> tuple[Path, list[str]]:
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.is_file() else exe
    return runner, ["-m", "jarvis", "app"]


def cmd_install_shortcuts(args: argparse.Namespace, overrides: dict[str, Any]) -> int:
    """Create Desktop / Start Menu (and optionally Startup) shortcuts that launch the app without a console."""
    if sys.platform != "win32":
        print("Solo disponible en Windows.")
        return 1
    config = load_config(overrides=overrides)
    runner, arguments = _shortcut_targets(config)
    appdata = Path(os.environ.get("APPDATA", ""))
    places = {
        "Escritorio": Path(os.environ.get("USERPROFILE", "")) / "Desktop" / "JARVIS.lnk",
        "Menú Inicio": appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "JARVIS.lnk",
    }
    if args.startup:
        places["Inicio de Windows"] = appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / \
            "JARVIS.lnk"
    for label, link in places.items():
        if args.remove:
            link.unlink(missing_ok=True)
            print(f"Eliminado: {label}")
            continue
        link.parent.mkdir(parents=True, exist_ok=True)
        script = (
            "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:JARVIS_LNK);"
            "$s.TargetPath=$env:JARVIS_TARGET;$s.Arguments=$env:JARVIS_ARGS;"
            "$s.WorkingDirectory=$env:JARVIS_CWD;$s.Description='JARVIS';$s.Save()"
        )
        env = {**os.environ, "JARVIS_LNK": str(link), "JARVIS_TARGET": str(runner),
               "JARVIS_ARGS": " ".join(arguments), "JARVIS_CWD": str(config.root)}
        result = subprocess.run(  # noqa: S603 - fixed command, values passed via environment
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],  # noqa: S607
            env=env, capture_output=True, text=True, check=False,
        )
        print(f"{'Creado' if result.returncode == 0 else 'Error'}: {label} → {link}")
    return 0
