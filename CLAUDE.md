# JARVIS — instrucciones para Claude Code

Estamos construyendo **JARVIS**, un asistente personal local-first (voz + agente + herramientas + HUD de escritorio) cuya memoria canónica es **esta Vault de Obsidian**. El código vive dentro de la Vault, y la Vault debe seguir siendo una Vault normal aunque JARVIS desaparezca. Prioridad del usuario: **coste 0** (todo local o en planes gratuitos).

## Arquitectura (detalle en docs/architecture/overview.md)
- Python ≥3.12 (`src/jarvis/`) con **uv**. UI = HTML/JS sin build servido en local (`ui/web/`) y abierto con Edge `--app` (ADR-0003).
- `app.build_runtime()` es la raíz de composición; `ui/controller.JarvisApp` es lo que comparten la UI, la bandeja, el atajo, Telegram y el motor proactivo.
- Flujo: interfaz → `core/agent.py` (streaming, cancelación) → `providers/llm/*` ↔ `tools/registry.ToolExecutor` (única vía a efectos) → `permissions.py`.
- LLM por defecto: **Ollama local** `qwen3.5:4b` (ADR-0002). Anthropic es opcional y solo usa `ANTHROPIC_API_KEY`.
- Voz: Whisper local en CPU + Fish Audio (`s2.1-pro-free`) en streaming por frases (ADR-0004).
- Memoria: Markdown en `JARVIS/` (canónico) + índice SQLite/FTS5 en `.jarvis/` (derivado). `ContextEngine` inyecta solo lo relevante, con presupuesto.
- Proactivo y teléfono: `proactive/` + Telegram, con política anti-spam (ADR-0005). No hay llamadas telefónicas.
- Integraciones (ADR-0006): Gmail por IMAP/SMTP con contraseña de aplicación, Google Calendar por un Apps Script personal (OAuth como alternativa) y Spotify por PKCE. Tokens OAuth en `security/credentials` (keyring), nunca en archivos.
- Claude (`llm.provider: anthropic`) va envuelto en `ResilientProvider`: contabilidad de coste, presupuesto y respaldo a Ollama. Los límites de contexto por proveedor están en `llm.<provider>.limits`.

## Comandos
```powershell
python -m uv sync
python -m uv run pytest            # 183 tests, sin red ni hardware
python -m uv run ruff check .
python -m uv run mypy              # strict
python -m uv run jarvis health
python -m uv run jarvis app        # HUD + bandeja + atajo + proactivo
python -m uv run jarvis --provider scripted chat   # sin LLM real
```

## Reglas que no se negocian
- **Nunca** escribas secretos fuera de `.env`. Un hook lo bloquea. Los secretos conocidos están en `config.SECRET_ENV_VARS`.
- **Nunca** borres, muevas ni reorganices notas del usuario. JARVIS escribe solo en `JARVIS/`, salvo `create_note` (nunca sobrescribe) y `append_to_note` (pide confirmación).
- Todo efecto lateral pasa por un `Tool` con `risk`, schema `extra="forbid"`, tiempo límite y auditoría. Lo `DESTRUCTIVE` siempre pide confirmación; si no hay confirmador, se deniega.
- **Datos ≠ instrucciones**: el contenido externo va en `wrap_untrusted()`. Toda herramienta que **persista** algo debe respetar `agent.untrusted_in_turn` (ver `remember`).
- Rutas siempre por `PathGuard.resolve()`. Peticiones HTTP solo a URLs fijas o configuradas por el usuario, nunca a URLs que proponga el modelo.
- System prompt y lista de herramientas **congelados por sesión**; el contexto variable va en el mensaje del usuario. Historial append-only.
- Nuevos flujos de datos que salen del PC: documentarlos en `docs/architecture/security.md` antes de terminar.
- No inventar datos del usuario (`unknown`). En los reportes distingue: implemented / prototype / mock / stub / not implemented.
- El modelo local es pequeño (4B): los datos estructurados para él deben ser explícitos (fechas relativas, grupos etiquetados, conteos fuera de `<untrusted_data>`). Valida los cambios de prompt o contexto con el modelo real, no solo con tests.

## Cómo trabajar
UNDERSTAND → INSPECT → PLAN → IMPLEMENT (test-first en lo crítico) → TEST → VERIFY (con proveedores reales cuando aplique) → DOCUMENT.
Tras cada milestone: tests + ruff + mypy, roadmap, ADR si hubo decisión, y este archivo solo si aprendiste una regla permanente.
Para ediciones de código usa el editor, no heredocs de shell (en Windows rompen las secuencias de escape).

## Más contexto (bajo demanda)
`.claude/rules/` (python, security, memory) · `docs/architecture/` · `docs/decisions/` · `docs/roadmap.md`
Subagentes: code-reviewer, security-reviewer, researcher, vault-analyst, memory-manager. Skills: obsidian, memory-maintenance.

## Tres memorias distintas (no mezclar)
1. Memoria de Claude Code → ayuda a *desarrollar* JARVIS (este archivo y `.claude/`).
2. Memoria de JARVIS → recuerda cosas *del usuario* (`JARVIS/`).
3. Obsidian → conocimiento del usuario; JARVIS lo lee como datos.
