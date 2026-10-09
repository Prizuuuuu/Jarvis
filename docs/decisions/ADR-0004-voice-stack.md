# ADR-0004 — Voz: Whisper local en CPU + Fish Audio (plan gratuito)

- Fecha: 2026-10-05
- Estado: aceptada

## Decisión
- **STT**: `faster-whisper`, modelo `small`, **CPU int8**, con la pista de vocabulario "JARVIS" y filtro VAD.
  - La GPU (6 GB) la ocupa el LLM local (~4.5 GB). Además, CPU int8 evita ~1 GB de librerías CUDA.
  - Medido: ~1.5–2 s para 3 s de audio (i5-13420H).
- **TTS**: Fish Audio, REST `POST /v1/tts` en streaming, `format=pcm` (16 bits, mono, 24 kHz) y modelo `s2.1-pro-free`. Verificado contra la documentación oficial el 2026-10-05.
  - El PCM evita un decodificador de MP3/Opus. 24 kHz da la mitad de ancho de banda que 44.1 kHz.
  - Medido: ~1.0–1.5 s hasta el primer audio.
- **Pipeline**: el LLM transmite en streaming; el texto se corta en frases, cada frase se sintetiza mientras suena la anterior y hay caché en disco para frases repetidas.
- **Interrupción**: el botón de detener, `Esc`, cualquier tecla en el modo voz de la CLI o volver a pulsar el micrófono cancelan la generación y silencian el audio al instante.

## Consecuencias
- El audio del micrófono nunca sale del PC. Sí sale el texto de las respuestas hacia Fish Audio. El plan gratuito permite que Fish use esas peticiones para mejorar su modelo (documentado en security.md).
- **Palabra de activación**: es opcional y está desactivada por defecto. Usa VAD + Whisper local, no un detector dedicado, así que consume CPU mientras está activa.
