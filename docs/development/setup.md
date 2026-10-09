# Setup

```powershell
cd D:\Jarvis\Jarvis
python -m uv sync
copy .env.example .env            # FISH_API_KEY y FISH_VOICE_ID; el resto es opcional
ollama pull qwen3.5:4b            # LLM local (una vez, ~3.4 GB)
python -m uv run jarvis health
python -m uv run jarvis install-shortcuts   # accesos directos en el Escritorio y el menú Inicio
```

- uv está instalado como paquete de Python, por eso se usa `python -m uv`.
- El modelo Whisper `small` (~460 MB) se descarga en `.jarvis/models/` en el primer uso de la voz.
- Abre Claude Code en la **raíz de la Vault** (`D:\Jarvis\Jarvis`) para que cargue `CLAUDE.md` y `.claude/`.
- Los overrides locales van en `config/local.yaml` (está en `.gitignore`). Por ejemplo:

```yaml
weather:
  city: Caracas
desktop:
  hotkey: ctrl+shift+space
proactive:
  briefing_time: "07:30"
```
