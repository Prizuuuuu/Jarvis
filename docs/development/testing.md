# Testing

```powershell
python -m uv run pytest        # 159 tests, sin red, sin claves, sin hardware de audio
python -m uv run ruff check .
python -m uv run mypy          # strict
```

| Archivo | Cubre |
|---|---|
| `test_config.py` | carga y merge de config, `.env`, enmascarado, una clave genérica nunca va a Anthropic |
| `test_security.py` | path traversal, exclusiones, secretos en logs, envoltorio anti-inyección |
| `test_tools_permissions.py` | política por riesgo y modos, suelo destructivo, se deniega sin confirmador, validación, tiempo límite, auditoría |
| `test_agent.py` | bucle, herramientas, errores, rechazo, máximo de iteraciones, rollback, ventana, prefijo congelado |
| `test_anthropic_provider.py` / `test_ollama_provider.py` | forma exacta de las peticiones, parseo, thinking, streaming |
| `test_notes.py` / `test_index_search.py` | parser de Markdown, índice incremental, ranking, filtros, inyección en la sintaxis FTS |
| `test_memory_context.py` | memoria (umbral, duplicados, caducidad), ContextEngine, **nota maliciosa que intenta escribir memoria** |
| `test_voice.py` | limpieza de texto hablado, división en frases, petición a Fish, caché, interrupción, cancelación |
| `test_ui.py` | token / Host / Origin / estáticos, turnos y eventos, exportar, confirmaciones (también por tiempo agotado), atajo, palabra de activación |
| `test_proactive.py` | horas de silencio, tiempo entre avisos, iCal con recurrencias, briefing con respaldo, motor, Telegram (autorización, prioridad, botones, token) |
| `test_dev_guard_hook.py` | hook de Claude Code |

## Validación manual con proveedores reales (no la hace el CI)
```powershell
jarvis health                                   # todo ✓ salvo integraciones opcionales
jarvis ask "¿qué tengo pendiente hoy?"          # Ollama
jarvis debug voice "Hola, soy JARVIS"           # micrófono + Whisper + Fish Audio
jarvis briefing --speak
jarvis app                                      # HUD
```
