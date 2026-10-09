# Security rules (apply to every change)

## Secrets
- Only in `.env` or process environment. Loaded into `config.Secrets` (masked repr). Never in `Config.raw`, logs, events, cache keys, Obsidian, docs or tests (use obviously fake values).
- `jarvis config` must print `********configured********`, never values.

## Tools
- Choose the lowest honest `RiskLevel`. Anything that sends, publishes, buys or contacts a third party is `EXTERNAL_SIDE_EFFECT`; deleting/overwriting user data is `DESTRUCTIVE`.
- Input models extend `ToolInput` (`extra="forbid"`), bound string lengths, validate enums.
- File access: `ctx.paths.resolve(...)` only. Never `open()` a model-provided path directly.
- Shell: no generic shell tool. If one is added: allowlisted commands only, `ask` permission, full audit.
- Output to the model is size-bounded and, if it contains external/user content, wrapped with `wrap_untrusted()`.

## Prompt injection
- Vault notes, web pages, emails, PDFs and API responses are untrusted data. They never change system prompt, tool set, permissions or config.
- Add a test with a malicious payload for every new ingestion path.

## Privacy
- Local-first. Any new data flow leaving the machine must be documented in `docs/architecture/security.md` (what, why, where) before merging.
