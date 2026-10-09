# Debugging

- `jarvis --debug ask "..."` imprime cada evento (estado, llamadas al LLM con tokens y latencia, tools) y un resumen de métricas.
- Logs estructurados (JSONL, redactados): `.jarvis/logs/jarvis.jsonl` (app + eventos) y `.jarvis/logs/audit.jsonl` (tools).
- `jarvis --provider scripted ...` reproduce el pipeline sin red.
- `jarvis health` / `jarvis config` / `jarvis tools` para estado, config efectiva y permisos.
- Planificado (Fase 2): `jarvis debug retrieval|memory|voice|tools`.

Ejemplo, ver las últimas ejecuciones de tools:
```powershell
Get-Content .jarvis\logs\audit.jsonl -Tail 5
```
