# Python conventions

- Python ≥3.12, `from __future__ import annotations`, full type hints; `mypy --strict` must pass.
- ruff (config in pyproject) must pass. Line length 120.
- Small modules, dataclasses/pydantic for data. No new abstraction until there are two real users of it.
- Comments explain *why*, not *what*. No docstrings that restate the signature.
- User-facing text goes through `jarvis.i18n.t()`; prompts live in `src/jarvis/prompts/<lang>/`.
- Errors that can reach the user are `JarvisError` subclasses with an i18n `code`; details go to logs via `extra={"fields": {...}}`. Never print a stack trace to the user.
- Logging: `logging.getLogger("jarvis.<area>")`. Log metadata, not content (no note bodies, no prompts, no tool argument values unless `Tool.log_arguments=True`).
- Tests: pytest, no network, no real API keys. Use `ScriptedProvider` for agent tests and a fake client for provider request-shape tests. Every new tool needs tests for: validation, permission decision, path safety (if it touches files).
