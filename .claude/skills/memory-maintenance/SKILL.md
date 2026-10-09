---
name: memory-maintenance
description: Periodic maintenance of JARVIS's memory and index - rebuild the index, find duplicate/expired/suspicious memories and report them for the user to decide. Use when the user asks to clean, check or repair JARVIS memory, or after changing the memory format.
---

# Memory maintenance

## Inputs
None required. Optional: a folder or kind to focus on.

## Procedure
1. `python -m uv run jarvis index --rebuild` — the index is derived; rebuilding is always safe.
2. `python -m uv run jarvis memory list` — inventory with importance and expiry.
3. Delegate the audit to the `memory-manager` subagent (duplicates, expired temporaries, contradictions, injected-looking or sensitive content, profile guesses).
4. Present findings to the user as a list of proposed actions. **Do not delete or edit memories without the user's explicit OK** — they are the user's notes.
5. If the user approves edits, make them in the Markdown files, then `jarvis index` again.

## Expected output
A short report: counts per kind, problems found, actions proposed/applied.

## Failure modes
- Index out of sync after manual edits → `jarvis index`.
- Corrupted index → `jarvis memory rebuild` (rebuilds from the vault; nothing is lost).
