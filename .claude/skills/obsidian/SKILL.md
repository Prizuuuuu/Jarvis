---
name: obsidian
description: Conventions for reading and writing this Obsidian vault from JARVIS code - folders JARVIS may touch, frontmatter, task syntax the indexer understands, and how to verify retrieval. Use when changing parsing, indexing, retrieval, memory writing or anything that creates notes.
---

# Obsidian conventions for JARVIS

## When to use
Any change to `memory/notes.py`, `retrieval/*`, `memory/store.py`, `tools/vault_tools.py`, or `proactive/*` code that writes notes.

## Rules
- JARVIS writes only under `vault.memory_dir` (default `JARVIS/`): `profile.md`, `memories/<kind>/`, `briefings/`, `reviews/`. Elsewhere only through `create_note` (new files, never overwrite) or `append_to_note` (asks the user).
- Never rename, move or delete user notes. Never rewrite frontmatter the user wrote.
- Frontmatter must be plain YAML that Obsidian Properties can show (scalars, lists; dates as `YYYY-MM-DD`).
- Task syntax understood by the indexer: `- [ ]` / `- [x]`, due dates `📅 2026-10-05` (Tasks plugin) or `due:: 2026-10-05` (Dataview).
- Links: use `[[Note name]]` for anything JARVIS writes that references notes.
- Excluded from indexing and tools: top-level entries in `vault.exclude` (code, config, docs, `.obsidian`, `.jarvis`…).

## Procedure to validate a change
1. `python -m uv run pytest tests/test_notes.py tests/test_index_search.py tests/test_memory_context.py`
2. Build a throwaway vault (copy `config/default.yaml` into `<tmp>/config/`, add `.obsidian/` and sample notes) and run from it:
   `jarvis index --rebuild`, `jarvis search "…" --explain`, `jarvis debug retrieval "…"`.
3. Ask the real model the affected question (`jarvis ask "…"`) and read the answer — small local models are sensitive to how context is presented.

## Failure modes
- Empty heading sections stealing result slots (fixed: empty sections are skipped).
- Absolute dates misread by the 4B model (use relative dates in model-facing text).
- Prefix matches on very short terms ("va" → "vault"): keep `MIN_PREFIX_LEN`.
