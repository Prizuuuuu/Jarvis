"""User-facing strings. Spanish is the default; add a language by adding a dict.

Prompts live in src/jarvis/prompts/<lang>/ as files, not here.
"""

from __future__ import annotations

from datetime import datetime

MESSAGES: dict[str, dict[str, str]] = {
    "es": {
        "error.unexpected": "Algo salió mal. Los detalles quedaron en el log.",
        "error.config": "La configuración no es válida: revisa config/default.yaml y config/local.yaml.",
        "error.provider_not_configured": "{what} no está configurado. Falta: {missing}.",
        "error.provider": "No pude contactar con el modelo de lenguaje en este momento.",
        "error.security": "Esa acción no está permitida por la política de seguridad.",
        "error.tool": "La herramienta falló. Los detalles quedaron en el log.",
        "context.now": "[contexto] ahora: {now}",
        "context.voice_mode": "[contexto] modo voz: responde en 1 a 3 frases habladas, sin listas, títulos ni "
                              "markdown; ofrece más detalle solo si lo piden.",
        "context.task_summary": "[contexto] tareas abiertas: {overdue} ATRASADAS (siguen pendientes hoy), "
                                "{today} con fecha de HOY, {week} en los próximos 7 días, {undated} sin fecha.",
        "agent.max_iterations": "Me detuve: la tarea requería demasiados pasos. ¿Lo divido en partes?",
        "agent.refusal": "No puedo ayudar con esa petición.",
        "agent.cancelled": "(interrumpido)",
        "agent.truncated": "(respuesta truncada por longitud)",
        "confirm.prompt": "JARVIS quiere ejecutar «{tool}» (riesgo: {risk}).\n  {summary}\n¿Confirmas? [s/N] ",
        "confirm.yes": "s,si,sí,y,yes",
        "tool.denied_policy": "Denegado por la política de permisos.",
        "tool.denied_user": "El usuario no confirmó la acción.",
        "tool.unknown": "Herramienta desconocida.",
        "tool.invalid_input": "Entrada inválida para la herramienta: {detail}",
        "tool.timeout": "La herramienta excedió el tiempo límite ({seconds}s).",
        "cli.chat_banner": "JARVIS — escribe 'salir' para terminar.",
        "cli.exit_words": "salir,exit,quit",
        "cli.not_implemented": "«{feature}» aún no está implementado (llega en la {phase}).",
        "health.ok": "✓",
        "health.warn": "⚠",
        "health.fail": "✗",
        "app.voice_unavailable": "La voz no está disponible. Revisa `jarvis health`.",
        "app.mic_failed": "No pude abrir el micrófono.",
        "app.confirm_title": "JARVIS necesita tu confirmación",
        "voice.no_tts": "La voz de salida no está disponible; responderé solo por texto",
        "voice.loading": "Cargando reconocimiento de voz…",
        "voice.banner": "Modo voz. Enter para hablar, Enter para terminar. Cualquier tecla interrumpe a JARVIS. "
                        "'q' para salir.",
        "voice.banner_hands_free": "Modo voz manos libres: habla cuando quieras; tras una pausa respondo. "
                                   "Cualquier tecla me interrumpe. Di 'salir' para terminar.",
        "voice.listening": "🎙 Escuchando…",
        "voice.press_to_talk": "\n[Enter] hablar · q salir > ",
        "voice.press_to_stop": "🎙 Escuchando… [Enter] para terminar ",
        "voice.nothing_heard": "(no te escuché)",
        "voice.goodbye": "Hasta luego.",
        "voice.interrupted": "(interrumpido)",
        "voice.tts_failed": "No pude generar la voz; la respuesta está arriba en texto",
    },
    "en": {
        "error.unexpected": "Something went wrong. Details are in the log.",
        "error.config": "Invalid configuration: check config/default.yaml and config/local.yaml.",
        "error.provider_not_configured": "{what} is not configured. Missing: {missing}.",
        "error.provider": "I couldn't reach the language model right now.",
        "error.security": "That action is not allowed by the security policy.",
        "error.tool": "The tool failed. Details are in the log.",
        "context.now": "[context] now: {now}",
        "context.voice_mode": "[context] voice mode: answer in 1 to 3 spoken sentences, no lists, headings or "
                              "markdown; offer more detail only if asked.",
        "context.task_summary": "[context] open tasks: {overdue} OVERDUE, {today} due TODAY, "
                                "{week} in the next 7 days, {undated} undated.",
        "agent.max_iterations": "I stopped: the task needed too many steps. Should I split it?",
        "agent.refusal": "I can't help with that request.",
        "agent.cancelled": "(interrupted)",
        "agent.truncated": "(response truncated by length)",
        "confirm.prompt": "JARVIS wants to run '{tool}' (risk: {risk}).\n  {summary}\nConfirm? [y/N] ",
        "confirm.yes": "y,yes",
        "tool.denied_policy": "Denied by permission policy.",
        "tool.denied_user": "The user did not confirm the action.",
        "tool.unknown": "Unknown tool.",
        "tool.invalid_input": "Invalid tool input: {detail}",
        "tool.timeout": "The tool exceeded its time limit ({seconds}s).",
        "cli.chat_banner": "JARVIS — type 'exit' to quit.",
        "cli.exit_words": "exit,quit",
        "cli.not_implemented": "'{feature}' is not implemented yet (arrives in {phase}).",
        "health.ok": "✓",
        "health.warn": "⚠",
        "health.fail": "✗",
        "app.voice_unavailable": "Voice is unavailable. Check `jarvis health`.",
        "app.mic_failed": "I couldn't open the microphone.",
        "app.confirm_title": "JARVIS needs your confirmation",
        "voice.no_tts": "Voice output is unavailable; I'll answer in text only",
        "voice.loading": "Loading speech recognition…",
        "voice.banner": "Voice mode. Enter to talk, Enter to stop. Any key interrupts JARVIS. 'q' to quit.",
        "voice.banner_hands_free": "Hands-free voice mode: just talk; I answer after a pause. Any key interrupts "
                                   "me. Say 'exit' to quit.",
        "voice.listening": "🎙 Listening…",
        "voice.press_to_talk": "\n[Enter] talk · q quit > ",
        "voice.press_to_stop": "🎙 Listening… [Enter] to stop ",
        "voice.nothing_heard": "(I didn't hear anything)",
        "voice.goodbye": "Goodbye.",
        "voice.interrupted": "(interrupted)",
        "voice.tts_failed": "I couldn't generate speech; the answer is shown above",
    },
}


WEEKDAYS = {
    "es": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
}


def format_now(now: datetime, lang: str = "es") -> str:
    """Locale-independent 'weekday YYYY-MM-DD HH:MM (UTC±hh:mm)' (Windows tz names are long and localized)."""
    days = WEEKDAYS.get(lang) or WEEKDAYS["es"]
    offset = now.strftime("%z")
    utc = f" (UTC{offset[:3]}:{offset[3:]})" if offset else ""
    return f"{days[now.weekday()]} {now:%Y-%m-%d %H:%M}{utc}"


def t(key: str, lang: str = "es", **kwargs: object) -> str:
    table = MESSAGES.get(lang) or MESSAGES["es"]
    template = table.get(key) or MESSAGES["es"].get(key) or key
    return template.format(**kwargs) if kwargs else template
