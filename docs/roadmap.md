# Roadmap

Leyenda: implemented · prototype · mock · stub · not implemented

## DONE
- **Fase 0 — Foundation** (2026-10-04): ADR-0001, uv, configuración, logging con redacción, auditoría, eventos, CLAUDE.md, `.claude/` (reglas, subagentes, hook), CI.
- **Fase 1 — Core** (2026-10-04): agente, sesión, herramientas, permisos, sandbox de rutas, CLI. LLM local por defecto (ADR-0002); Anthropic opcional (no validado con la API real).
- **Fase 2 — Memoria Obsidian** (2026-10-05): parser de notas, índice SQLite/FTS5 incremental por secciones, búsqueda híbrida explicable, ContextEngine con presupuesto, `JARVIS/` (perfil `unknown`, recuerdos con frontmatter), herramientas `search_vault`/`list_tasks`/`remember`/`create_note`/`append_to_note`, CLI `index`/`search`/`tasks`/`memory`/`debug retrieval`. Escenarios del MVP validados con el modelo real.
- **Fase 3 — Voz** (2026-10-05): Whisper local (CPU), Fish Audio TTS en streaming con caché, pipeline por frases, interrupción, `jarvis voice`/`say`/`debug voice`. Validada de extremo a extremo con audio sintetizado (~3 s desde el fin de la frase hasta la voz).
- **Fase 4 — Escritorio** (2026-10-05): HUD según `interfaz.png` (ADR-0003), servidor local seguro, Edge en modo app, bandeja, atajo global para hablar, palabra de activación opcional, cámara (vista previa local), clima, estadísticas, exportar conversación, confirmaciones en la UI, accesos directos.
- **Fase 5 — Proactivo** (2026-10-05): motor con política anti-spam, briefing y repaso (con propuestas de memoria), avisos de tareas, calendario iCal con recurrencias, recordatorios de eventos, Telegram (avisos, chat, notas de voz, confirmaciones con botones). ADR-0005.
- Seguridad transversal: protección contra envenenamiento de memoria, `tzdata` para zonas horarias en Windows, el servidor no registra el token.
- 159 tests · ruff · mypy strict.
- **Integraciones** (2026-10-05, ADR-0006): Gmail (IMAP/SMTP, enviar con confirmación), Google Calendar (OAuth, leer/crear/mover/borrar), Spotify Premium (PKCE), tokens en el Administrador de credenciales; Claude con streaming, presupuesto y respaldo local. 176 tests. **Pendiente de vincular por el usuario.**

## PENDIENTE DE REVISIÓN POR EL USUARIO
- Probar el micrófono real (`jarvis debug voice`) y el atajo `Ctrl+Shift+Espacio` en la app.
- Configurar la ciudad (`weather.city`) y, si quiere, `CALENDAR_ICS_URL` y Telegram.

## NEXT
- Fase 6 — Agente avanzado: planificación multi-paso, subagentes, investigación web (con fuentes), automatización de flujos.
- Selección automática de ruta del LLM por tarea; resumen comprimido de turnos antiguos.
- Streaming token a token en el proveedor de Anthropic.

## BACKLOG
- Llamadas telefónicas (Twilio u otro; de pago).
- Servidor siempre encendido para avisos con el PC apagado.
- Búsqueda semántica local (embeddings) si se miden fallos de recuperación.
- Escritura en calendario (requiere OAuth).
- Herramienta de shell con lista blanca (solo si hace falta).
- Instalador nativo (Tauri) si se quiere distribuir.
