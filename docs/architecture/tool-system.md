# Sistema de herramientas y permisos

Estado: **implementado y testeado**.

## Contrato (`tools/base.py`)
`Tool(name, description, input_model, handler, risk, timeout_seconds, log_arguments, summarize)`
- `input_model`: pydantic `ToolInput` con `extra="forbid"`. El JSON schema que ve el modelo y la validación salen de la misma fuente.
- Salida: `ToolResult(ok, content, data, error)`. `content` va al modelo (máx. 12 000 caracteres); `data` es para la UI y los tests.

## Puerta única (`tools/registry.py::ToolExecutor.execute`)
1. La herramienta existe.
2. Se valida la entrada.
3. `PermissionManager.decide()`.
4. Si toca preguntar, se llama al `Confirmer`. Sin confirmer, se deniega.
5. Se ejecuta en un hilo con tiempo límite.
6. Se trunca la salida.
7. Se audita y se emiten `TOOL_CALLED`/`TOOL_FINISHED`.

Los errores vuelven al modelo como `tool_result` con `is_error`; nunca rompen el bucle.

## Riesgo → política por defecto
| RiskLevel | Por defecto | Notas |
|---|---|---|
| READ_ONLY / LOW_RISK / REVERSIBLE | se permite | |
| EXTERNAL_SIDE_EFFECT | se pregunta | enviar, publicar, comprar, contactar a terceros |
| DESTRUCTIVE | se pregunta | **suelo duro**: la config puede denegarlas, nunca pre-aprobarlas |

Modos (`permissions.mode`): `silent`, `confirm`, `always_confirm`, `disabled`. Hay overrides por herramienta en `permissions.tools` (por defecto `append_to_note: ask`).

## Herramientas

| Herramienta | Riesgo | Permiso | Qué hace |
|---|---|---|---|
| `get_current_time` | read_only | permitido | fecha y hora local |
| `read_note` | read_only | permitido | lee una nota (paginada, como `untrusted_data`) |
| `list_folder` | read_only | permitido | lista carpetas y notas |
| `search_vault` | read_only | permitido | búsqueda híbrida por secciones |
| `list_tasks` | read_only | permitido | tareas abiertas (hoy / atrasadas / semana / todas) |
| `get_calendar` | read_only | permitido | eventos del feed iCal (solo si está configurado) |
| `remember` | low_risk | permitido* | guarda memoria en `JARVIS/memories/` (*umbral, petición explícita y protección contra envenenamiento) |
| `create_note` | reversible | permitido | crea una nota **nueva** (nunca sobrescribe) |
| `append_to_note` | reversible | **pregunta** | añade texto al final de una nota existente |

No hay borrado de notas ni shell: no los necesita ningún flujo actual. Si se añaden, serán `DESTRUCTIVE`, con lista blanca para la shell y auditoría.

`jarvis tools` muestra cada herramienta con su riesgo y su permiso efectivo.
