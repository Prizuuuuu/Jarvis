"""Structured JSON-lines logging with secret redaction, plus lightweight latency metrics.

Two streams under <data_dir>/logs/:
  jarvis.jsonl  application/developer log
  audit.jsonl   every tool execution (who/what/decision/result), append-only
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_KEY_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)(api[_-]?key|token|password|secret|authorization)\s*[=:]\s*\S+"),
]
REDACTED = "***REDACTED***"


class Redactor:
    """Removes known secret values and secret-shaped strings from text."""

    def __init__(self, secret_values: Iterable[str] = ()) -> None:
        self._values = sorted({v for v in secret_values if v and len(v) >= 6}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for value in self._values:
            text = text.replace(value, REDACTED)
        for pattern in _KEY_PATTERNS:
            text = pattern.sub(REDACTED, text)
        return text

    def redact_obj(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self(obj)
        if isinstance(obj, dict):
            return {k: self.redact_obj(v) for k, v in obj.items()}
        if isinstance(obj, list | tuple):
            return [self.redact_obj(v) for v in obj]
        return obj


class JsonLineFormatter(logging.Formatter):
    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self.redactor = redactor

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            entry.update(fields)
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return self.redactor(json.dumps(self.redactor.redact_obj(entry), ensure_ascii=False, default=str))


def setup_logging(log_dir: Path, redactor: Redactor, level: str = "INFO") -> None:
    """Route the `jarvis` logger tree to JSON-lines files. Console output stays user-facing only."""
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("jarvis")
    root.setLevel(level)
    root.propagate = False
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    formatter = JsonLineFormatter(redactor)
    for name, target in (("jarvis", "jarvis.jsonl"), ("jarvis.audit", "audit.jsonl")):
        handler = logging.FileHandler(log_dir / target, encoding="utf-8")
        handler.setFormatter(formatter)
        if name == "jarvis":
            # The audit logger propagates into the root file too; keep the main file free of it.
            handler.addFilter(lambda r: not r.name.startswith("jarvis.audit"))
            root.addHandler(handler)
        else:
            logging.getLogger(name).addHandler(handler)


def log(logger: logging.Logger, msg: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, msg, extra={"fields": fields})


class Metrics:
    """In-process latency/counter collector. Enough for `jarvis debug` and session summaries."""

    def __init__(self) -> None:
        self.timings: dict[str, list[float]] = defaultdict(list)
        self.counters: dict[str, int] = defaultdict(int)

    @contextmanager
    def timer(self, name: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.timings[name].append((time.perf_counter() - start) * 1000)

    def incr(self, name: str, n: int = 1) -> None:
        self.counters[name] += n

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            name: {"count": len(v), "avg_ms": round(sum(v) / len(v), 1), "max_ms": round(max(v), 1)}
            for name, v in self.timings.items()
            if v
        }
        out.update(self.counters)
        return out
