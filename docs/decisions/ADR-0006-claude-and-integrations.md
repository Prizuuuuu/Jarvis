# ADR-0006 — Claude como LLM principal (opcional) e integraciones Gmail / Google Calendar / Spotify

- Fecha: 2026-10-05
- Estado: aceptada
- Modifica: ADR-0002 (el LLM local deja de ser el único; pasa a respaldo cuando Claude está activo)

## Contexto
El usuario va a pagar la API de Claude para obtener la máxima calidad, y pide conectar Gmail (leer, resumir, enviar), Google Calendar (leer y crear) y Spotify (tiene Premium).

## Decisiones
1. **Claude con protecciones** (`providers/llm/resilient.py`):
   - Modelo por defecto `claude-opus-5-5`, con effort bajo para conversar y alto para razonar; Haiku 4.5 en la ruta rápida (extracción de memorias).
   - Streaming token a token para la voz y `eager_input_streaming` en las herramientas. Si el JSON de una herramienta no se puede parsear, el turno se reintenta (como máximo 3 veces).
   - **Contabilidad de coste** con precios configurables y **presupuesto diario y mensual**. Al alcanzarlo, o si la API no responde, el turno lo atiende **Ollama local**. Nunca se cambia de modelo a mitad de una frase ya emitida.
   - **Límites por proveedor** (`llm.<provider>.limits`): con Claude, 30 turnos / 60 000 caracteres de historial y 12 000 de contexto de la Vault; con el modelo local se mantienen 12 / 14 000 / 3 000.
2. **Gmail por IMAP/SMTP con contraseña de aplicación**, no por la Gmail API. Los scopes de Gmail son "restringidos": una app personal no verificada recibe tokens de 7 días o necesita una auditoría de seguridad. IMAP es gratis, no caduca y se puede revocar.
3. **Google Calendar mediante un Google Apps Script personal** (`integrations/calendar_script.py` y `apps_script/jarvis_calendar.gs`). Es el método recomendado.
   - El usuario no pudo publicar la app OAuth: Google pide una página principal y una política de privacidad, y en modo prueba los tokens caducan a los 7 días.
   - El script corre en la cuenta del usuario como "Aplicación web: Ejecutar como Yo, acceso Cualquiera". Exige un secreto de 48 caracteres generado en local (comparación en tiempo constante), acepta solo POST, rangos de 62 días como máximo y campos acotados.
   - El secreto vive en `.env`; el `.gs` generado, en `.jarvis/` (ignorado por git) y en el portapapeles, nunca en stdout.
   - El cliente sigue la redirección 302 de Apps Script como GET.
   - **Alternativa** (también implementada): Calendar API v3 con OAuth (loopback + PKCE, `calendar.events`) mediante `jarvis google auth`.
4. **Spotify por la Web API con PKCE** (sin client secret). Desde 2026 exige Premium al dueño de la app; la búsqueda devuelve como máximo 10 resultados (usamos 5).
5. **Tokens OAuth en el Administrador de credenciales de Windows** (`keyring`), no en archivos. Las claves estáticas siguen en `.env`.
6. **Permisos**:
   - `send_email` es EXTERNAL_SIDE_EFFECT: siempre se confirma, mostrando el borrador completo.
   - `create/move_calendar_event` es REVERSIBLE, pero pide confirmación por configuración.
   - `delete_calendar_event` es DESTRUCTIVE.
   - Spotify es LOW_RISK y se permite sin preguntar.

## Consecuencias
- Con Claude activo, **los fragmentos de notas, correos y eventos usados en cada turno se envían a Anthropic**. Documentado en `security.md`; se vuelve a local con `llm.provider: ollama`.
- Sin internet, JARVIS sigue funcionando con el modelo local, aunque las integraciones en la nube no responderán.
- Dependencia nueva: `keyring`.
