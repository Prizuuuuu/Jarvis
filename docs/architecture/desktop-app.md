# App de escritorio (HUD)

Estado: **implementada**. Validada con capturas sin ventana y con la API contra la app real; el uso interactivo lo revisará el usuario. Decisión en [ADR-0003](../decisions/ADR-0003-desktop-shell.md). Diseño: [interfaz.png](../design/interfaz.png).

## Arranque
`jarvis app` (o el acceso directo creado con `jarvis install-shortcuts`):
1. `JarvisApp` (runtime + voz perezosa + `EventHub`).
2. `JarvisServer` en `127.0.0.1:<puerto aleatorio>` con token.
3. Ventana: `msedge --app=…` con su perfil en `.jarvis/browser-profile`.
4. Icono en la bandeja (abrir · silenciar · salir), atajo global `desktop.hotkey` (mantener pulsado para hablar), escucha por palabra de activación (si está activada), `ProactiveEngine` y `TelegramService`.

Cerrar la ventana no detiene JARVIS: sigue en la bandeja. "Salir" desde la bandeja lo detiene todo.

## Pantalla
- **Arriba**: logo, estado de conexión, reloj y fecha, clima y botón de ajustes.
- **Izquierda**: estadísticas del sistema (CPU, RAM, disco), clima (Open-Meteo), cámara (solo vista previa local, apagada por defecto, con captura) y tiempo activo (sesión, comandos, carga).
- **Centro**: el orbe cambia de color y animación según el estado (`idle`, `listening`, `thinking`, `executing`, `speaking`, `waiting_confirmation`, `error`) y reacciona al nivel de audio. Debajo, la línea de estado y los botones de cámara, micrófono (mantener para hablar o clic para alternar) y teclado.
- **Derecha**: conversación con respuestas en streaming, etiquetas de herramientas usadas, notas consultadas y 🧠 cuando se guarda memoria. Botones **Limpiar** y **Exportar conversación** (.md).
- **Ajustes**: responder con voz, silenciar, palabra de activación y estado (`jarvis health`).
- **Confirmaciones**: diálogo modal (Esc cancela). Si nadie responde en 120 s, se deniega.

## API (todas requieren `X-Jarvis-Token`, salvo `/api/ping`)
| Método | Ruta | |
|---|---|---|
| GET | `/api/state` | instantánea para pintar la UI (estado, ajustes, conversación, confirmaciones pendientes) |
| GET | `/api/events?t=` | SSE: `state_changed`, `user`, `assistant_start`, `delta`, `assistant`, `tool_called`, `confirm`, `notification`, `level`, `error`… |
| GET | `/api/stats` · `/api/weather` · `/api/health` · `/api/export` | |
| POST | `/api/message` `{text, speak?}` · `/api/voice/start` · `/api/voice/stop` · `/api/interrupt` · `/api/confirm` `{id, approved}` · `/api/clear` · `/api/settings` | |
