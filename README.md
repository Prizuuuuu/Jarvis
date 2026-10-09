# JARVIS — Personal AI Operating System

Asistente personal **local-first** que vive dentro de esta Vault de Obsidian: te escucha, te habla, conoce tus notas y tareas, recuerda lo importante y te avisa de lo que importa.
Obsidian es su memoria canónica; todo lo demás (índice, cachés, logs) es derivado y reconstruible.

> Si JARVIS desapareciera mañana, la Vault seguiría siendo una Vault normal de Obsidian.

Coste base: **0** (LLM local con Ollama, Whisper local, Fish Audio gratis, Open-Meteo, Telegram). Opcional: **Claude** (de pago, con presupuesto y respaldo local automático).

## Uso diario

| Quiero… | Cómo |
|---|---|
| Abrir JARVIS | acceso directo **JARVIS** del Escritorio, o `python -m uv run jarvis app` |
| Hablarle | mantén **Ctrl + Shift + Espacio** (desde cualquier ventana) o el botón 🎙 y suelta al terminar |
| Escribirle | el cuadro "Escribe un mensaje…" |
| Callarlo | **Esc**, el botón ■, o vuelve a pulsar el micrófono |
| Que recuerde algo | "Recuérdame que prefiero las reuniones por la tarde" → nota en `JARVIS/memories/` |
| Ver qué tengo hoy | "¿Qué tengo pendiente hoy?" (lee tareas `- [ ]` con `📅 AAAA-MM-DD` y tu calendario) |
| Briefing / repaso | automáticos a las 08:00 y 21:00 con la app abierta; o `jarvis briefing --speak` / `jarvis review --save` |
| Avisos en el teléfono | ver "Telegram" abajo |

Cerrar la ventana no apaga JARVIS (sigue en la bandeja, junto al reloj). Para salir: icono → **Salir**.

## Instalación

```powershell
cd D:\Jarvis\Jarvis
python -m uv sync                    # dependencias
copy .env.example .env               # rellena FISH_API_KEY y FISH_VOICE_ID
ollama pull qwen3.5:4b               # LLM local (~3.4 GB, una vez)
python -m uv run jarvis health       # todo debería salir ✓ (salvo lo opcional)
python -m uv run jarvis install-shortcuts            # accesos directos
python -m uv run jarvis install-shortcuts --startup  # opcional: arrancar con Windows
```

### Conexiones (todas opcionales)
Los valores van en `.env` (ábrelo con `notepad D:\Jarvis\Jarvis\.env`). Después de cambiar `.env`, cierra y vuelve a abrir JARVIS.

**Clima**: en `config/local.yaml`, `weather:` y debajo `  city: TuCiudad` (ya está Caracas).

**Claude (de pago, máxima calidad)**
1. Entra en **platform.claude.com** → *Billing* → añade créditos (prepago; p. ej. 10–20 USD) y, en *Limits*, pon un límite mensual.
2. *API Keys* → **Create Key** → nombre `JARVIS` → copia la clave (`sk-ant-…`).
3. En `.env`: `ANTHROPIC_API_KEY=sk-ant-…`
4. En `config/local.yaml` añade:
   ```yaml
   llm:
     provider: anthropic
   ```
5. `python -m uv run jarvis llm test` (una petición mínima, cuesta una fracción de centavo).
6. Gasto: `python -m uv run jarvis llm usage`. Presupuesto en `config/local.yaml` → `llm.anthropic.daily_budget_usd` / `monthly_budget_usd` (por defecto 2 USD/día y 30 USD/mes). Al alcanzarlo, o sin internet, JARVIS sigue funcionando con el modelo local.

**Gmail (leer, resumir, enviar)**
1. Activa la verificación en 2 pasos: myaccount.google.com/security.
2. **myaccount.google.com/apppasswords** → nombre `JARVIS` → copia las 16 letras.
3. En `.env`: `GMAIL_ADDRESS=tu@gmail.com` y `GMAIL_APP_PASSWORD=abcd efgh ijkl mnop`.
4. `python -m uv run jarvis gmail test`.
Antes de enviar cualquier correo, JARVIS te muestra el borrador completo y pide confirmación.

**Google Calendar (leer y crear eventos)**: unos 5 minutos, una sola vez, sin Google Cloud y sin caducidad.
1. `python -m uv run jarvis google script`. Genera en tu PC una clave secreta (se guarda en `.env`), copia el código del puente al portapapeles y abre script.google.com.
2. En script.google.com: borra lo que haya, **pega** (Ctrl+V) y **guarda** (Ctrl+S); ponle de nombre `JARVIS`.
3. Elige la función **testJarvis** → ▶ **Ejecutar** → **Revisar permisos** → tu cuenta → **Configuración avanzada → Ir a JARVIS (no seguro)** → **Permitir**. Es tu propio script; el aviso sale porque Google no lo ha revisado.
4. **Implementar → Nueva implementación** → tipo **Aplicación web** → *Ejecutar como*: **Yo** · *Quién tiene acceso*: **Cualquier usuario** → **Implementar** → copia la URL que termina en `/exec`.
5. Pégala en la terminal donde sigue esperando el comando. JARVIS prueba la conexión y la guarda.

Comprueba con `python -m uv run jarvis google test`. Crear o mover eventos pide confirmación; borrar, siempre.
(Alternativa con Google Cloud + OAuth: `jarvis google auth` con `GOOGLE_CLIENT_ID`/`SECRET`. Exige publicar la app; en modo prueba caduca cada 7 días.)

**Spotify (Premium)**
1. **developer.spotify.com/dashboard** → inicia sesión con tu cuenta Premium → **Create app**: nombre `JARVIS`, descripción `asistente personal`, Redirect URI **`http://127.0.0.1:8888/callback`** (exacto), marca **Web API** → Save.
2. *Settings* → copia el **Client ID**.
3. En `.env`: `SPOTIFY_CLIENT_ID=…`
4. `python -m uv run jarvis spotify auth` → **Aceptar** en el navegador.
5. Ten Spotify abierto (en el PC o el móvil) para que pueda reproducir. Ejemplos: "pon Bohemian Rhapsody", "pausa", "sube el volumen a 70", "¿qué suena?".

**Telegram (avisos y chat desde el móvil)**
1. En Telegram, **@BotFather** → `/newbot` → nombre `JARVIS` → usuario terminado en `bot` → copia el token.
2. En `.env`: `TELEGRAM_BOT_TOKEN=…`
3. `python -m uv run jarvis telegram pair` y envía al bot el código de 6 dígitos que aparece.
4. `python -m uv run jarvis telegram test`.

**Llamadas telefónicas**: no implementadas (requieren un servicio de pago).

Comprueba todo con `python -m uv run jarvis health`.

## Velocidad (cómo bajar el tiempo de respuesta)

Tiempos medidos en este PC:

| Paso | Ahora | Palanca |
|---|---|---|
| Carga del modelo tras 10 min sin uso | ~7 s (la primera vez tras instalar, ~100 s) | La app **lo precarga al abrirse**. Para que dure más cargado sin dejarlo siempre: `llm.ollama.keep_alive: 30m` en `config/local.yaml` |
| Respuesta del LLM | 1–6 s | Menos contexto: `retrieval.max_context_chars: 2000`, `agent.history_chars: 8000`. Modelo más pequeño: `qwen3.5:2b` (más rápido, menos listo) |
| Voz → texto (Whisper) | 1.5–2 s | `voice.stt.model: base` (≈2× más rápido, algo menos preciso en español) |
| Texto → voz (Fish) hasta oír la primera palabra | 1–1.5 s | `voice.tts.latency: low`; tu conexión a internet es el factor principal |
| **Total de voz (terminas de hablar → JARVIS habla)** | **~3 s** | las anteriores + tener la app abierta (Whisper y el LLM precargados) |

Para máxima calidad (de pago): `llm.provider: anthropic` + `ANTHROPIC_API_KEY`.

## Línea de comandos

```text
jarvis app | chat | ask "…" | voice [--hands-free] | say "…"
jarvis health | config | tools
jarvis index [--rebuild] | search "…" [--explain] | tasks [--scope today|overdue|week|all_open]
jarvis memory list|search|explain|rebuild|init
jarvis briefing [--speak] | review [--save] | telegram pair|test | install-shortcuts [--startup] [--remove]
jarvis llm test|usage | gmail test | google auth|test|logout | spotify auth|test|logout
jarvis debug retrieval|memory|tools|voice
```

## Estructura

```text
CLAUDE.md            instrucciones para Claude Code (desarrollo)
config/default.yaml  configuración; tus cambios en config/local.yaml (no se sube a git)
src/jarvis/          código        tests/   159 tests        docs/   arquitectura, ADRs, roadmap
JARVIS/              memoria de JARVIS (perfil, recuerdos, briefings, repasos) — Markdown normal
.jarvis/             datos derivados (índice, cachés, modelos, logs) — oculta para Obsidian
```

Privacidad (qué sale de tu PC y a dónde): [docs/architecture/security.md](docs/architecture/security.md) · Estado: [docs/roadmap.md](docs/roadmap.md)
