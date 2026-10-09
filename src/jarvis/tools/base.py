"""Tool contract. Every action the agent can take is a Tool; there is no other path to side effects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from jarvis.config import Config
    from jarvis.security.paths import PathGuard


class RiskLevel(StrEnum):
    READ_ONLY = "read_only"
    LOW_RISK = "low_risk"
    REVERSIBLE = "reversible"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"
    DESTRUCTIVE = "destructive"


class ToolInput(BaseModel):
    """Base for tool inputs. Unknown fields are rejected so the model can't smuggle parameters."""

    model_config = ConfigDict(extra="forbid")


class ToolResult(BaseModel):
    """Output schema shared by all tools."""

    ok: bool
    content: str = ""                     # text for the model (already size-bounded by the tool)
    data: dict[str, Any] | None = None    # structured payload for UI/tests; not sent to the model
    error: str | None = None

    @classmethod
    def success(cls, content: str, **data: Any) -> ToolResult:
        return cls(ok=True, content=content, data=data or None)

    @classmethod
    def failure(cls, error: str) -> ToolResult:
        return cls(ok=False, error=error)


@dataclass(frozen=True)
class ToolContext:
    config: Config
    paths: PathGuard
    session_id: str


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[ToolInput]
    handler: Callable[[Any, ToolContext], ToolResult]
    risk: RiskLevel
    timeout_seconds: float = 10.0
    # Only log argument values for tools whose inputs are known to be non-sensitive.
    log_arguments: bool = False
    # Shown in confirmation prompts; receives the validated input.
    summarize: Callable[[Any], str] | None = None
    tags: tuple[str, ...] = field(default=())

    def input_schema(self) -> dict[str, Any]:
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        return schema
