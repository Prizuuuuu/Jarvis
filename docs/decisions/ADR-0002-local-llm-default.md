# ADR-0002 — LLM local (Ollama) como proveedor por defecto

- Fecha: 2026-10-04
- Estado: aceptada
- Reemplaza parcialmente: ADR-0001 §5 (Anthropic como proveedor por defecto)

## Contexto
El usuario quiere un coste 0 mientras sea posible. Investigación (2026-10):
- La API de Anthropic no tiene plan gratuito permanente, y las suscripciones Claude (Free/Pro/Max) no pueden usarse en apps de terceros desde febrero de 2026.
- Los planes gratuitos de API en la nube no encajan con datos personales. El de Gemini, por ejemplo, permite usar las entradas para entrenamiento y que personas las revisen.
- El PC tiene una RTX 4050 (6 GB). Ollama 0.35 está instalado.

## Decisión
- `llm.provider: ollama` por defecto, con `qwen3.5:4b` (~3.4 GB; soporta tools y thinking).
- `OllamaProvider` usa `/api/chat` nativo con el cliente HTTP de la stdlib, sin dependencia nueva.
- Anthropic se queda como proveedor opcional (`llm.anthropic.routes`) y lee **solo** `ANTHROPIC_API_KEY`. Se elimina el fallback a `LLM_API_KEY`, para no mandar nunca una clave de otro proveedor a Anthropic.
- `base_url` en loopback. Los modelos "cloud" de Ollama no se usan, porque sacarían datos del PC.

## Consecuencias
- Privacidad total y funcionamiento offline del LLM.
- Menor calidad de razonamiento que Claude, más errores en tareas multi-paso y mayor latencia. Mitigaciones: herramientas bien descritas, contexto mínimo y la ruta `reasoning` con `think: true`.
- Ventana de contexto limitada (`num_ctx: 8192`): el presupuesto de contexto de la Fase 2 debe respetarlo.
- Para volver a Claude: `--provider anthropic` y definir `ANTHROPIC_API_KEY`.
