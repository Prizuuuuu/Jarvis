# Sistema de agente

Estado: **implementado y validado** con Ollama local (`qwen3.5:4b`). El proveedor de Anthropic está implementado y probado con un cliente falso, pero **no se ha validado contra la API real** (requiere una clave de pago).

## Bucle (`core/agent.py`)

```text
run(texto, on_text=None, cancel=None, channel="text"|"voice"|"telegram")
  ├─ mensaje user = ContextEngine.build(texto) [+ pista de modo voz] + texto
  └─ hasta max_tool_iterations:
       Session.window(turnos, caracteres) → LLMProvider.complete(on_text=…)   # streaming
       REFUSAL     → mensaje en lenguaje claro
       TOOL_USE    → ToolExecutor por cada llamada → UN mensaje user con todos los tool_result
       PAUSE       → reenviar
       MAX_TOKENS  → texto + aviso de truncado
       END         → respuesta
  cancel.set()  → TurnCancelled: se conserva la respuesta parcial, se cierran los tool_use pendientes
  error         → rollback del turno, estado ERROR, excepción tipada hacia la interfaz
```

- **Estados** (`STATE_CHANGED`): `idle, listening, thinking, executing, speaking, waiting_confirmation, error`.
- **`untrusted_in_turn`**: se activa en cuanto entran en el turno notas o resultados de herramientas. Lo usa la protección contra envenenamiento de memoria.

## LLMProvider
Interfaz en `providers/llm/base.py`, con tipos propios. `complete(..., on_text)` transmite los deltas de texto, y el callback puede lanzar una excepción para cancelar.

### Ollama — por defecto ([ADR-0002](../decisions/ADR-0002-local-llm-default.md))
- `/api/chat` nativo con el cliente HTTP de la stdlib; en streaming NDJSON cuando hay `on_text`.
- Ollama no asigna ids a las tool calls: se generan aquí, y los resultados vuelven como `role: "tool"` con `tool_name`.
- `think` por ruta, `num_ctx` 8192, `keep_alive` 10m.

### Anthropic — opcional, de pago
- SDK `anthropic` 1.x (`client.beta.messages`). Opus 5.5 con effort bajo para chat y alto para razonar; Haiku 4.5 como ruta rápida.
- Adaptive thinking, `fallbacks: "default"` y prompt caching.
- Historial append-only: tras recortar la ventana se quitan los bloques de thinking de turnos anteriores, con `drop_block` como red de seguridad.
- Hoy entrega el texto completo al final; el streaming token a token está pendiente.

### Scripted
Doble de pruebas determinista; con `on_text` emite palabra a palabra. **No es un modelo.**

## Particularidades con un modelo pequeño (4B)
Lo que se ha medido y mitigado:
- Omitía tareas vencidas al preguntarle por "hoy". Se mitigó con grupos "ATRASADAS (siguen pendientes hoy)" y conteos fuera del bloque de datos.
- Se confundía con fechas absolutas. El briefing usa ahora fechas relativas.
- Por voz respondía demasiado largo. Se añadió la pista de modo voz.

El razonamiento complejo sigue siendo más débil que con un modelo grande.

## Pendiente
- Selección automática de ruta por tarea (hoy todo usa `default`; el briefing usa una llamada aparte).
- Resumen comprimido de turnos antiguos.
- Fase 6: subagentes, planificación multi-paso, investigación web.
