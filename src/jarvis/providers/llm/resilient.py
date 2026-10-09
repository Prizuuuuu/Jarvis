"""Cost ledger + budget + offline fallback around a paid LLM provider.

- Every response's token usage is priced (per-model USD/MTok from config) and added to a daily/monthly
  ledger in .jarvis/usage.json.
- When the daily or monthly budget is reached, or the paid API is unreachable, the turn is served by
  the fallback (local Ollama), so JARVIS keeps working offline and never overspends.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from datetime import date
from pathlib import Path
from typing import Any

from jarvis.errors import ProviderError, ProviderNotConfigured
from jarvis.providers.llm.base import LLMProvider, LLMResponse, Message, TextCallback, ToolSpec, Usage

logger = logging.getLogger("jarvis.llm")


class UsageLedger:
    def __init__(self, path: Path, prices: dict[str, dict[str, float]]) -> None:
        self.path = path
        self.prices = prices
        self._lock = threading.Lock()
        self.data: dict[str, Any] = {"days": {}}
        if path.is_file():
            with contextlib.suppress(ValueError, OSError):
                self.data = json.loads(path.read_text(encoding="utf-8"))

    def cost(self, model: str, usage: Usage) -> float:
        price = self.prices.get(model) or next((p for m, p in self.prices.items() if model.startswith(m)), None)
        if not price:
            return 0.0
        return (usage.input_tokens * price.get("input", 0) + usage.output_tokens * price.get("output", 0)
                + usage.cache_read_tokens * price.get("cache_read", 0)
                + usage.cache_write_tokens * price.get("cache_write", price.get("input", 0) * 1.25)) / 1_000_000

    def record(self, model: str, usage: Usage, today: date | None = None) -> float:
        amount = self.cost(model, usage)
        key = (today or date.today()).isoformat()
        with self._lock:
            day = self.data["days"].setdefault(key, {"usd": 0.0, "calls": 0, "input": 0, "output": 0})
            day["usd"] = round(day["usd"] + amount, 6)
            day["calls"] += 1
            day["input"] += usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
            day["output"] += usage.output_tokens
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        return amount

    def spent_today(self, today: date | None = None) -> float:
        return float(self.data["days"].get((today or date.today()).isoformat(), {}).get("usd", 0.0))

    def spent_month(self, today: date | None = None) -> float:
        prefix = (today or date.today()).strftime("%Y-%m")
        return sum(float(v.get("usd", 0)) for k, v in self.data["days"].items() if k.startswith(prefix))


class ResilientProvider:
    """Paid primary provider with budget enforcement and fallback to a local provider."""

    def __init__(self, primary: LLMProvider, fallback: LLMProvider | None, ledger: UsageLedger, *,
                 daily_budget: float | None = None, monthly_budget: float | None = None) -> None:
        self.primary = primary
        self.fallback = fallback
        self.ledger = ledger
        self.daily_budget = daily_budget
        self.monthly_budget = monthly_budget
        self.name = primary.name
        self.last_route: str = primary.name

    def health(self) -> tuple[bool, str]:
        ok, detail = self.primary.health()
        spent = f"hoy ${self.ledger.spent_today():.2f}"
        if self.daily_budget:
            spent += f" de ${self.daily_budget:.2f}"
        spent += f" · mes ${self.ledger.spent_month():.2f}"
        if self.monthly_budget:
            spent += f" de ${self.monthly_budget:.2f}"
        backup = f" · respaldo: {self.fallback.name}" if self.fallback else ""
        return ok, f"{detail} · {spent}{backup}"

    def over_budget(self) -> str | None:
        if self.daily_budget is not None and self.ledger.spent_today() >= self.daily_budget:
            return "daily budget reached"
        if self.monthly_budget is not None and self.ledger.spent_month() >= self.monthly_budget:
            return "monthly budget reached"
        return None

    def complete(self, *, system: str, messages: list[Message], tools: list[ToolSpec], route: str = "default",
                 history_rewritten: bool = False, on_text: TextCallback | None = None) -> LLMResponse:
        reason = self.over_budget()
        if reason is None:
            emitted = [False]

            def tracked(delta: str) -> None:
                emitted[0] = True
                assert on_text is not None
                on_text(delta)

            try:
                response = self.primary.complete(system=system, messages=messages, tools=tools, route=route,
                                                 history_rewritten=history_rewritten,
                                                 on_text=tracked if on_text else None)
                self.ledger.record(response.model, response.usage)
                self.last_route = self.primary.name
                return response
            except (ProviderError, ProviderNotConfigured) as exc:
                # Missing/invalid key or outage: keep working locally. Never switch models halfway through
                # a sentence that was already spoken/shown.
                if self.fallback is None or emitted[0]:
                    raise
                reason = f"primary failed: {exc.detail}"
        if self.fallback is None:
            raise ProviderError(f"LLM unavailable ({reason}) and no fallback configured")
        logger.warning("using fallback llm", extra={"fields": {"reason": reason, "fallback": self.fallback.name}})
        self.last_route = self.fallback.name
        return self.fallback.complete(system=system, messages=messages, tools=tools, route=route,
                                      history_rewritten=history_rewritten, on_text=on_text)
