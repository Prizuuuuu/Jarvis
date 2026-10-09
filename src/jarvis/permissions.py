"""Central permission policy. The agent never decides on its own whether an action is allowed."""

from __future__ import annotations

import logging
from enum import StrEnum

from jarvis.tools.base import RiskLevel, Tool

logger = logging.getLogger("jarvis.permissions")


class Decision(StrEnum):
    ALLOW = "always_allow"
    ASK = "ask"
    DENY = "deny"


class Mode(StrEnum):
    SILENT = "silent"                  # only destructive tools ask
    CONFIRM = "confirm"                # risk-based defaults
    ALWAYS_CONFIRM = "always_confirm"  # everything that isn't read-only asks
    DISABLED = "disabled"              # everything that isn't read-only is denied


_DEFAULTS: dict[RiskLevel, Decision] = {
    RiskLevel.READ_ONLY: Decision.ALLOW,
    RiskLevel.LOW_RISK: Decision.ALLOW,
    RiskLevel.REVERSIBLE: Decision.ALLOW,
    RiskLevel.EXTERNAL_SIDE_EFFECT: Decision.ASK,
    RiskLevel.DESTRUCTIVE: Decision.ASK,
}


class PermissionManager:
    def __init__(self, mode: str = "confirm", overrides: dict[str, str] | None = None) -> None:
        self.mode = Mode(mode)
        self.overrides: dict[str, Decision] = {}
        for name, value in (overrides or {}).items():
            # Accept both a bare string and the {permission: x} shape used in docs.
            raw = value.get("permission") if isinstance(value, dict) else value
            self.overrides[name] = Decision(str(raw))

    def decide(self, tool: Tool) -> Decision:
        if self.mode is Mode.DISABLED and tool.risk is not RiskLevel.READ_ONLY:
            return Decision.DENY

        decision = self.overrides.get(tool.name)
        if decision is None:
            decision = _DEFAULTS[tool.risk]
            if self.mode is Mode.SILENT and tool.risk is RiskLevel.EXTERNAL_SIDE_EFFECT:
                decision = Decision.ALLOW
            if self.mode is Mode.ALWAYS_CONFIRM and tool.risk is not RiskLevel.READ_ONLY:
                decision = Decision.ASK

        # Hard floor: destructive actions always need explicit confirmation. Config can deny them,
        # never pre-approve them.
        if tool.risk is RiskLevel.DESTRUCTIVE and decision is Decision.ALLOW:
            logger.warning(
                "always_allow ignored for destructive tool",
                extra={"fields": {"tool": tool.name}},
            )
            decision = Decision.ASK
        return decision
