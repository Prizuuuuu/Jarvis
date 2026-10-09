# Sistema de voz

Estado: **implementado**. Validado de extremo a extremo con Fish Audio real y Whisper local; la prueba con micrófono real está pendiente de que la haga el usuario. Decisiones en [ADR-0004](../decisions/ADR-0004-voice-stack.md).

```text
mic ─(push-to-talk / hotkey / wake word)→ Recorder (16 kHz) → WhisperLocalSTT
   → Agent.run(on_text=…, channel="voice")  ── streaming de tokens (Ollama)
   → SentenceSplitter → speakable() (sin markdown ni emojis) → CachedTTS(FishAudioTTS) → Player
```

## Piezas
| Módulo | Qué hace |
|---|---|
| `providers/stt/whisper_local.py` | faster-whisper `small`, CPU int8, VAD, pista "JARVIS"; carga perezosa + `warmup()` |
| `providers/tts/fish_audio.py` | REST en streaming, PCM 16 bits mono 24 kHz, `s2.1-pro-free`; errores 401/402/red tipados |
| `providers/tts/cache.py` | `hash(texto+voz+ajustes)` → PCM en `.jarvis/cache/tts`, LRU de 200 MB; no guarda audio interrumpido |
| `voice/audio.py` | `Recorder` (push-to-talk y VAD por energía) y `Player` (cola sin bloqueo, `stop()` inmediato), con remuestreo si el dispositivo lo exige |
| `voice/speech.py` | `SentenceSplitter` y `Speaker` (un hilo sintetiza frase a frase mientras suena la anterior) |
| `voice/assistant.py` | escuchar → transcribir → responder hablando; `interrupt()` corta LLM y audio |
| `ui/wakeword.py` | opcional: "Jarvis, …" mediante VAD + Whisper local |

## Latencias medidas (2026-10-05, este PC)
| Tramo | Valor |
|---|---|
| Whisper `small` CPU, 3 s de audio | 1.5–2.0 s |
| LLM local + Fish hasta el primer audio | 1.0–1.5 s |
| **Fin de tu frase → JARVIS empieza a hablar** | **~3 s** |
| Primera petición tras 10 min sin uso | +~100 s (Ollama recarga el modelo en GPU) |

Cómo bajarlas: ver la sección "Velocidad" del README.

## Modo voz
El agente recibe `[contexto] modo voz: responde en 1 a 3 frases…`, una pista por turno que no altera el system prompt.
