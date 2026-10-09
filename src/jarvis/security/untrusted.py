"""Prompt-injection containment: DATA ≠ INSTRUCTIONS.

Content from the vault, the web, email, files or APIs is wrapped in an explicit envelope before it
reaches the model. The system prompt tells the model that anything inside the envelope is data.
The wrapper also neutralises attempts to close the envelope early.
"""

from __future__ import annotations

import re

_OPEN = "<untrusted_data"
_CLOSE = "</untrusted_data>"
_TAG_RE = re.compile(r"</?\s*untrusted_data[^>]*>", re.IGNORECASE)


def wrap_untrusted(content: str, source: str) -> str:
    safe_source = re.sub(r'[^\w\s./:\-#@]', "_", source)[:200]
    body = _TAG_RE.sub("[tag removed]", content)
    return f'{_OPEN} source="{safe_source}">\n{body}\n{_CLOSE}'
