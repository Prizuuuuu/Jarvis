# ADR-0005 — Proactividad dentro de la app y teléfono vía Telegram

- Fecha: 2026-10-05
- Estado: aceptada

## Decisión
- El **motor proactivo** corre dentro de `jarvis app` (un hilo, se evalúa cada 30 s). No hay un servicio aparte ni tareas programadas de Windows.
  - Hace el briefing de la mañana, el repaso nocturno, avisos de tareas atrasadas y de tareas de hoy aún abiertas, y recordatorios de eventos.
- **Anti-spam** (`NotificationPolicy`, con estado en `.jarvis/proactive.json`):
  - umbral de prioridad;
  - horas de silencio (solo la prioridad `high` las rompe);
  - tiempo mínimo entre avisos del mismo tema;
  - cada trabajo diario se ejecuta una sola vez.
- **Calendario**: feed iCal de solo lectura (`CALENDAR_ICS_URL`). Funciona con Google, Outlook o iCloud sin OAuth ni coste.
- **Teléfono**: un bot de Telegram (gratis).
  - Envía avisos con prioridad ≥ `telegram.min_priority`.
  - Permite conversar por texto o nota de voz.
  - Muestra botones para las confirmaciones de herramientas.
  - Solo atiende al chat vinculado con `jarvis telegram pair`.
- **Llamadas telefónicas**: **no implementadas**. Requieren un servicio de pago (p. ej. Twilio). El usuario prioriza coste 0; queda en el backlog.

## Consecuencias
- Sin la app abierta (PC apagado o JARVIS cerrado) no hay avisos. Para tenerlos 24/7 haría falta un servidor siempre encendido.
- Los mensajes con el chat vinculado pasan por los servidores de Telegram, sin cifrado de extremo a extremo.
