# ADR-0003 — App de escritorio: servidor local + ventana de Edge en modo app

- Fecha: 2026-10-05
- Estado: aceptada
- Resuelve: ADR-0001 §2 (UI pendiente)

## Contexto
El usuario eligió el diseño HUD de `docs/design/interfaz.png`. No hay Node ni Rust instalados, y la conexión a internet es lenta (instalar Rust + Node + crates supone varios GB). Requisitos: ventana rápida, bandeja del sistema, atajo global, micrófono, audio, notificaciones y funcionamiento en segundo plano.

## Decisión
- **Backend**: el proceso Python de JARVIS sirve la UI con `http.server` (stdlib) en `127.0.0.1` y un puerto aleatorio. Los eventos van en tiempo real por **Server-Sent Events**.
- **Ventana**: Microsoft Edge (preinstalado en Windows 11) con `--app=URL`. Es una ventana sin pestañas ni barra de direcciones y usa un perfil propio en `.jarvis/browser-profile`.
- **Bandeja**: `pystray`. **Atajo global**: `RegisterHotKey` vía `ctypes`, sin hooks de teclado de terceros. **Notificaciones**: las del icono de la bandeja.
- **Audio**: lo gestiona el backend (`sounddevice`), no el navegador. Así el atajo funciona aunque la ventana esté cerrada.
- **Instancia única**: `.jarvis/app.json`. Un segundo `jarvis app` solo reabre la ventana.

## Seguridad
Hay token aleatorio por arranque para todas las APIs, validación de `Host` (contra DNS rebinding), rechazo de POST de otro origen, una CSP estricta y ficheros estáticos solo desde el paquete. Está cubierto por `tests/test_ui.py`.

## Alternativas descartadas
- **Tauri + React**: es la mejor opción si se necesitara un instalador nativo, pero requiere Rust y Node. Se puede adoptar más tarde sin tocar el core, porque usaría la misma API HTTP.
- **pywebview**: depende de `pythonnet`, sin garantías en Python 3.14.
- **Electron**: pesado y también requiere Node.

## Consecuencias
- Cero toolchains nuevos; las dependencias añadidas son `pystray`, `pillow` y `psutil`.
- La UI es HTML/CSS/JS sin build (`src/jarvis/ui/web/`).
- Si Edge no está, se usa el navegador por defecto.
