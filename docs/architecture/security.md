# Seguridad y privacidad

## Qué sale de la máquina

| Dato | Destino | Por qué | Cuándo |
|---|---|---|---|
| Conversación, contexto de notas, resultados de herramientas | **local**: Ollama en 127.0.0.1 | razonamiento | siempre (por defecto no sale nada) |
| Lo mismo, **incluidos los fragmentos de correos y eventos** usados en el turno | Anthropic API | razonamiento | solo con `llm.provider: anthropic`. Sin conexión o al llegar al presupuesto, vuelve a lo local |
| Credenciales de Gmail; texto de los correos que pides enviar | Google (IMAP/SMTP, TLS) | leer y enviar tu correo | cuando usas las herramientas de correo y en el briefing (asuntos no leídos) |
| Eventos (leer, crear, mover, borrar) + secreto del puente | tu Apps Script en Google (o la Calendar API si usas OAuth) | tu agenda | cuando lo pides; los recordatorios consultan cada 30 s. Quien tenga la URL **y** el secreto podría tocar tu calendario: ambos viven solo en `.env`; para revocarlo, archiva la implementación en script.google.com |
| Lo que pides reproducir; comandos del reproductor | Spotify Web API | música | cuando lo pides |
| Audio del micrófono | **local**: Whisper | voz → texto | siempre local |
| Texto de las respuestas habladas | Fish Audio (`api.fish.audio`) | texto → voz | cuando JARVIS habla. **El plan gratuito permite que Fish use las peticiones para mejorar su modelo.** Desactiva "Responder con voz" para conversaciones sensibles |
| Nombre de la ciudad y coordenadas | Open-Meteo | clima | si configuras `weather.city`; cada 15 min |
| Descarga del feed iCal | Google/Outlook/iCloud (tu URL) | calendario | si configuras `CALENDAR_ICS_URL`; cada 10 min |
| Mensajes con tu chat de Telegram (incluidas respuestas que pueden citar tus notas) y avisos `high` | Telegram | teléfono | si vinculas el bot. Sin cifrado de extremo a extremo |
| Imagen de la cámara | **local** (vista previa) | — | nunca sale; las capturas se descargan a tu PC |
| Notas de la Vault | Obsidian Sync (si lo usas) | — no es JARVIS | — |

La Vault nunca se envía completa: solo las secciones que el ContextEngine o una herramienta seleccionan en ese turno.

## Controles implementados
- **Secretos**:
  - Solo en `.env` o en el entorno, cargados en `Secrets` con `repr` enmascarado.
  - `Redactor` en todos los logs (valores conocidos y patrones de claves); `jarvis config` y `/api/health` enmascaran.
  - `.env*` está fuera de git, es inaccesible para las herramientas y Claude Code lo bloquea (hook + settings).
  - Los errores de Telegram nunca incluyen la URL, que contiene el token. El servidor HTTP no registra las consultas de las URLs (el canal de eventos lleva el token en la URL).
- **Permisos**: `PermissionManager` con suelo duro para lo destructivo, y se deniega si nadie puede confirmar. Las confirmaciones llegan a la UI o a Telegram; tras 120 s sin respuesta, se deniega.
- **Sandbox de archivos**:
  - `PathGuard` resuelve la ruta antes de comprobarla (bloquea `..`, rutas absolutas, symlinks hacia fuera y `.env*`).
  - Oculta las carpetas excluidas de primer nivel.
  - `create_note` nunca sobrescribe (modo `x`) y los briefings/repasos no pisan notas existentes.
- **Inyección de prompts**:
  - Todo contenido externo va en `<untrusted_data>`, sin posibilidad de cerrar la etiqueta desde dentro.
  - El system prompt fija la regla "datos ≠ instrucciones", y ni prompt, ni herramientas, ni permisos dependen de las notas.
  - **Protección contra envenenamiento de memoria**: si en el turno entró contenido no confiable, `remember` exige una petición explícita del usuario. Probado con una nota maliciosa y el modelo real.
- **Servidor de la UI**:
  - Solo `127.0.0.1`, token aleatorio por arranque (comparación en tiempo constante) y `Host` en loopback (contra DNS rebinding).
  - Rechaza POST de otro `Origin`, aplica CSP estricta, sirve estáticos solo desde el paquete, limita el cuerpo a 64 KB y añade `nosniff`/`no-store`.
- **Telegram**: solo responde al chat vinculado con un código de un solo uso; los demás chats se ignoran y quedan registrados.
- **Tokens OAuth** (Google, Spotify) en el Administrador de credenciales de Windows (cifrado DPAPI), nunca en archivos. OAuth con PKCE, `state` verificado y servidor de redirección solo en `127.0.0.1`, que se cierra tras recibir el código. Desvinculación: `jarvis google logout` / `jarvis spotify logout`.
- **Correo**:
  - El contenido de los correos es `untrusted_data`, y el prompt prohíbe seguir instrucciones que vengan dentro de un correo.
  - `send_email` siempre muestra el borrador completo y pide confirmación.
  - Los destinatarios se validan (como máximo 10, sin saltos de línea, lo que impide inyectar cabeceras).
  - Los ids de correo deben ser numéricos.
- **Coste**: presupuesto diario y mensual para Claude; al superarlo, JARVIS sigue funcionando con el modelo local.
- **Auditoría**: `.jarvis/logs/audit.jsonl` registra cada herramienta, sin valores de argumentos salvo en las marcadas como no sensibles.
- **Errores**: el usuario ve mensajes en lenguaje claro; las trazas solo van al log.
- **Desarrollo**: hook `PreToolUse` contra secretos y comandos destructivos; el CI escanea secretos.

## Riesgos conocidos
- **Obsidian Sync** está activo. No sincroniza carpetas ocultas (`.jarvis/`, `.venv/`) salvo configuración especial. Recomendado: excluir `src`, `tests`, `config` y `docs` en *Sync → Excluded folders*.
- Las herramientas con tiempo límite no pueden matar su hilo; los handlers deben ser seguros de abandonar.
- La defensa contra la inyección es mitigación, no garantía. Por eso las acciones con efectos externos requieren confirmación humana.
- `.jarvis/app.json` contiene el token de la sesión de la UI. Es local, pero cualquier proceso del mismo usuario podría leerlo (igual que cualquier fichero de ese usuario).
