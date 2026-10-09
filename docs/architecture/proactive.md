# Asistente proactivo

Estado: **implementado**. Validado con el modelo real (briefing y repaso) y con tests del motor. Decisión en [ADR-0005](../decisions/ADR-0005-proactive-and-phone.md).

## Qué hace (dentro de `jarvis app`)
| Trabajo | Cuándo | Prioridad | Salida |
|---|---|---|---|
| Briefing | `briefing_time` (08:00), una vez al día, si la app está abierta antes de las 12:00 | medium | notificación + voz + `JARVIS/briefings/fecha.md` |
| Repaso | `review_time` (21:00), una vez al día | medium | notificación + `JARVIS/reviews/fecha.md` |
| Tareas atrasadas | en cada ciclo; un aviso agrupado cada 8 h | medium | notificación |
| Tareas de hoy aún abiertas | después de `afternoon_check` (15:00), una vez | medium | notificación |
| Evento próximo | `event_reminder_minutes` (15) antes | **high** | notificación + voz + Telegram |

`jarvis briefing [--speak]` y `jarvis review [--save]` los ejecutan a mano.

## Anti-spam (`proactive/policy.py`)
- Prioridad mínima (`minimum_priority`).
- Horas de silencio (`quiet_hours`, cruzan la medianoche). Solo `high` las rompe.
- Tiempo mínimo entre avisos del mismo tema; el estado se guarda en `.jarvis/proactive.json` y sobrevive a reinicios.
- Silenciar desde la bandeja o los ajustes detiene la voz y los avisos.

## Briefing y repaso (`proactive/briefing.py`)
- Los datos se recopilan de forma determinista: tareas (fechas **relativas**, que los modelos pequeños interpretan mejor), agenda de hoy, clima y notas modificadas hoy.
- El LLM solo redacta, en una llamada aparte que no toca el historial. Si falla, se usa el texto determinista.
- Tareas completadas = abiertas en el briefing de la mañana y cerradas por la noche.
- El repaso propone memorias (JSON parseado de forma defensiva). **No se guardan solas.**

## Teléfono (Telegram, `integrations/telegram.py`)
- Configuración:
  1. `TELEGRAM_BOT_TOKEN` en `.env` (crea el bot con @BotFather).
  2. `jarvis telegram pair`: envía el código de 6 dígitos al bot desde tu teléfono; el `chat_id` se guarda en `config/local.yaml`.
  3. `jarvis telegram test` envía un mensaje de prueba.
- Uso: avisos con prioridad ≥ `telegram.min_priority` (por defecto `high`), y chat por texto o notas de voz (transcritas con Whisper local). Las confirmaciones llegan como botones.
- Solo responde al chat vinculado; los demás se ignoran y quedan registrados.
- **Llamadas**: no implementadas (requieren un servicio de pago).

## Calendario (`integrations/calendar_ics.py`)
- Solo lectura desde `CALENDAR_ICS_URL` (la "dirección secreta en formato iCal" de Google, Outlook o iCloud) o desde un `.ics` local (`calendar.ics_path`).
- Soporta eventos simples, de todo el día, recurrencias `DAILY`/`WEEKLY` (con `BYDAY`, `INTERVAL`, `COUNT`, `UNTIL`), `EXDATE` y cancelados. Otras recurrencias muestran solo la primera ocurrencia (nunca se inventan fechas).
- Herramienta `get_calendar` y agenda en el contexto cuando la pregunta es sobre tu día.
