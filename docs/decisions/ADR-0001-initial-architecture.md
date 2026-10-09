# ADR-0001 — Arquitectura inicial

- Fecha: 2026-10-04
- Estado: aceptada

## Contexto
Vault de Obsidian nueva en Windows 11. Disponible: Python 3.14 + uv, git, GPU RTX 4050. No disponibles: Node, Rust. El brief sugería Tauri + React + TypeScript, permitiendo sustituirlo si el entorno lo justificaba.

## Decisiones

1. **Core en Python (≥3.12), gestionado con uv.**
   Es lo único instalado, y el ecosistema que necesita el MVP (Whisper local con CUDA, SQLite FTS5, SDK oficial de Anthropic, posibles embeddings locales) es más maduro en Python. Las interfaces TypeScript del brief se implementan como `Protocol`s.

2. **UI de escritorio: se decide en Fase 4.** Opciones: (a) Tauri + React hablando con el core por un servidor local (requiere instalar Rust + Node); (b) pywebview + HTML/JS (sin toolchain nuevo). El core no depende de esa decisión: toda UI usa `build_runtime()`.

3. **Código en `src/jarvis/`, memoria en `JARVIS/`.** En Windows `jarvis/` y `JARVIS/` serían la misma carpeta.

4. **Datos derivados en `.jarvis/` (oculta).** Obsidian no la muestra y Obsidian Sync no la sincroniza; git la ignora.

5. **Anthropic como primer LLMProvider**, Opus 5.5 por defecto con effort bajo para chat, Haiku 4.5 para tareas rápidas; configurable por rutas. Bucle de agente propio (no el tool runner del SDK) porque necesitamos el gate de permisos/confirmación, eventos, y control del historial append-only.

6. **Prefijo congelado por sesión** (system prompt + tools); contexto variable en el mensaje de usuario. Mejora caché y es requisito para reenviar bloques de thinking.

7. **Dependencias mínimas**: `anthropic`, `pydantic` (ya transitiva del SDK; schemas + validación de tools), `pyyaml`. `.env` con parser propio de 10 líneas en vez de `python-dotenv`. Sin base vectorial externa.

8. **Git en la raíz de la Vault**, con `.obsidian/workspace*.json` ignorado y las notas versionadas.

## Consecuencias
- Si se elige Tauri, habrá dos lenguajes y un puente local (HTTP/WebSocket) entre UI y core.
- Python 3.14 es muy reciente; si alguna dependencia de voz no tiene wheels, uv puede fijar 3.12 sin cambiar código (`requires-python >=3.12`).
- No se ha validado aún contra la API real de Anthropic (no había key en el entorno).
