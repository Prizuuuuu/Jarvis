# Arquitectura — visión general

Estado: Fases 0–5 implementadas y validadas con los proveedores reales (Ollama, Whisper, Fish Audio y Open-Meteo). Ver [roadmap](../roadmap.md).
Decisiones: [ADR-0001](../decisions/ADR-0001-initial-architecture.md) · [0002 LLM local](../decisions/ADR-0002-local-llm-default.md) · [0003 escritorio](../decisions/ADR-0003-desktop-shell.md) · [0004 voz](../decisions/ADR-0004-voice-stack.md) · [0005 proactivo/teléfono](../decisions/ADR-0005-proactive-and-phone.md)

## Entorno real

| Elemento | Valor | Consecuencia |
|---|---|---|
| SO | Windows 11 | Código en `src/jarvis/` y memoria en `JARVIS/`, para que no colisionen sin distinguir mayúsculas |
| Toolchain | Python 3.14 + uv; sin Node ni Rust | Core y backend de UI en Python; la UI es HTML/JS sin build |
| Hardware | i5-13420H, 16 GB, RTX 4050 6 GB | LLM local en GPU (~4.5 GB); Whisper en CPU |
| Red | Lenta (~2 Mbps medidos) | Modelos pequeños, PCM a 24 kHz, cachés |

## Componentes

```text
 Interfaces:   CLI (jarvis …)   Desktop HUD (Edge --app + tray + hotkey)   Telegram   Wake word
                     │                    │  HTTP+SSE (127.0.0.1, token)      │          │
                     ▼                    ▼                                   ▼          ▼
               app.build_runtime ◄── ui/controller.JarvisApp (turnos en hilo, confirmaciones, EventHub)
                     │                    │                 │
                     │            voice/assistant ── STT (Whisper local) · TTS (Fish Audio, streaming, caché)
                     ▼
 core/agent.py ── bucle con streaming y cancelación ── providers/llm (Ollama | Anthropic | scripted)
   │                     │
   │                     └── tools/registry.ToolExecutor ── permissions · security/paths · untrusted
   │                            tools: vault (search, tasks, read, remember, create/append) · calendar · time
   ▼
 retrieval/context.ContextEngine ── retrieval/search (FTS5 + cobertura + recencia + importancia)
   │                                 retrieval/index (SQLite incremental, por secciones)
   │                                 memory/store (JARVIS/ en Markdown) · integrations/calendar_ics
   ▼
 proactive/service.ProactiveEngine ── policy (silencio, enfriamiento, prioridad) · briefing/review
 events.EventBus → observability (JSONL con redacción, auditoría, métricas)
```

## Principios aplicados
- **Raíz de composición única**: `app.build_runtime`. Encima de ella, `JarvisApp` es lo que comparten todas las interfaces de larga vida.
- **Única vía a efectos laterales**: `ToolExecutor`. Lo destructivo siempre pide confirmación, y si nadie puede confirmar, se deniega.
- **Prefijo congelado**: el system prompt y las tools no cambian durante la sesión. El contexto variable va en el mensaje del usuario.
- **Datos ≠ instrucciones**: el contenido externo se envuelve en `<untrusted_data>`. Además, si ha entrado contenido no confiable en el turno, la memoria solo se escribe si el usuario lo pide.
- **Obsidian canónico**: `.jarvis/` es derivado y reconstruible (índice, cachés, logs, perfil del navegador, estado proactivo).
- **Un solo proceso, sin servicios**: SQLite y ficheros locales; APIs externas solo donde aportan (TTS, clima, Telegram, calendario).

## Layout

```text
src/jarvis/
  app.py              composition root (Runtime)
  cli.py cli_voice.py cli_app.py
  core/               agent, session
  providers/llm|stt|tts/
  retrieval/          index, search, context
  memory/             notes (parser), store (JARVIS/)
  tools/              base, registry, builtin, vault_tools, calendar_tools
  voice/              audio, speech (frases→TTS), assistant, factory
  ui/                 controller, server, desktop, hotkey, wakeword, web/{index.html,style.css,app.js}
  proactive/          policy, briefing, service
  integrations/       weather, calendar_ics, telegram
  security/           paths, untrusted
  prompts/es|en/system.md
JARVIS/               memoria humana (perfil, recuerdos, briefings, repasos)
.jarvis/              derivado (index, cache/tts, models, logs, browser-profile, proactive.json)
```

Documentos: [agent-system](agent-system.md) · [memory-system](memory-system.md) · [tool-system](tool-system.md) · [voice-system](voice-system.md) · [desktop-app](desktop-app.md) · [proactive](proactive.md) · [security](security.md)
