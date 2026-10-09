# JARVIS memory rules (product, not Claude Code memory)

- Obsidian Markdown is canonical. Indexes/embeddings in `.jarvis/` are derived and must be rebuildable from the vault alone (`jarvis index --rebuild`).
- JARVIS writes only inside `vault.memory_dir` (default `JARVIS/`) unless the user explicitly asks otherwise. It never reorganises existing notes.
- Not every conversation is memory. A memory candidate has: content, type (episodic|semantic|procedural|temporary), importance, confidence, source, created, expires.
- Persist only if importance ≥ `memory.minimum_importance` (or the user explicitly asked to remember). Temporary memories carry `expires`.
- "Explicit" is decided from the user's own words, never from a model-controlled argument. If untrusted data (notes, tool output) entered the turn, only an explicit request may write memory (memory-poisoning guard).
- Reviews/briefings propose memories; they never save them on their own.
- Memory notes use Obsidian-compatible YAML frontmatter (type, category, importance, confidence, source, created, updated, expires). No proprietary formats.
- Never invent facts about the user. Unknown fields are `unknown`.
- Retrieval returns sections, not whole notes, within an explicit token budget.
