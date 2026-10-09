"""Request/response mapping for the Anthropic provider, using a fake client (no network)."""

from types import SimpleNamespace
from typing import Any

import pytest

from jarvis.errors import ProviderNotConfigured
from jarvis.providers.llm.anthropic_provider import (
    BETA_FALLBACK,
    BETA_THINKING_BINDING,
    AnthropicProvider,
)
from jarvis.providers.llm.base import Message, StopReason, ToolCall, ToolOutcome, ToolSpec

ROUTES = {
    "default": {"model": "claude-opus-5-5", "effort": "low", "thinking": "adaptive",
                "max_tokens": 16000, "fallbacks": "default"},
    "fast": {"model": "claude-haiku-4-5", "effort": None, "thinking": "none", "max_tokens": 2048},
}


class Block(SimpleNamespace):
    def model_dump(self, **_: Any) -> dict[str, Any]:
        return {k: v for k, v in vars(self).items() if v is not None}


class FakeClient:
    def __init__(self, response: Any) -> None:
        self.requests: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self._response = response

    def _create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return self._response


def response(*blocks: Block, stop: str = "end_turn") -> SimpleNamespace:
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=3,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(content=list(blocks), stop_reason=stop, model="claude-opus-5-5", usage=usage)


TOOLS = [ToolSpec("get_current_time", "time", {"type": "object", "properties": {}})]


def test_default_route_request_shape() -> None:
    client = FakeClient(response(Block(type="text", text="hola")))
    p = AnthropicProvider(None, ROUTES, client=client)
    out = p.complete(system="SYS", messages=[Message("user", text="hi")], tools=TOOLS)
    req = client.requests[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["thinking"]["type"] == "adaptive"
    assert req["thinking"]["block_binding"]["prefix_mismatch_behavior"] == "drop_block"
    assert req["output_config"] == {"effort": "low"}
    assert req["fallbacks"] == "default"
    assert set(req["betas"]) == {BETA_THINKING_BINDING, BETA_FALLBACK}
    assert "budget_tokens" not in str(req)
    assert "tool_choice" not in req  # forced tool choice 400s on current models
    assert req["tools"][0]["name"] == "get_current_time"
    assert out.text == "hola" and out.stop is StopReason.END
    assert out.usage.cache_read_tokens == 3


def test_fast_route_has_no_thinking_or_effort() -> None:
    client = FakeClient(response(Block(type="text", text="ok")))
    AnthropicProvider(None, ROUTES, client=client).complete(
        system="S", messages=[Message("user", text="x")], tools=[], route="fast")
    req = client.requests[0]
    assert "thinking" not in req and "output_config" not in req and "betas" not in req


def test_tool_use_parsing_and_raw_replay() -> None:
    client = FakeClient(response(
        Block(type="thinking", thinking="", signature="sig1"),
        Block(type="tool_use", id="tu_1", name="get_current_time", input={}),
        stop="tool_use",
    ))
    p = AnthropicProvider(None, ROUTES, client=client)
    out = p.complete(system="S", messages=[Message("user", text="hora")], tools=TOOLS)
    assert out.stop is StopReason.TOOL_USE
    assert out.tool_calls == [ToolCall("tu_1", "get_current_time", {})]

    history = [
        Message("user", text="hora"),
        out.as_message(),
        Message("user", tool_outcomes=[ToolOutcome("tu_1", "14:00")]),
    ]
    req = p.build_request("S", history, TOOLS, "default", history_rewritten=False)
    assistant = req["messages"][1]["content"]
    assert assistant[0] == {"type": "thinking", "thinking": "", "signature": "sig1"}  # replayed unchanged
    assert req["messages"][2]["content"][0]["type"] == "tool_result"


def test_thinking_stripped_only_from_previous_turns_after_rewrite() -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "s"}
    history = [
        Message("user", text="old turn"),
        Message("assistant", raw=[thinking, {"type": "text", "text": "a"}]),
        Message("user", text="current turn"),
        Message("assistant", raw=[thinking, {"type": "tool_use", "id": "t", "name": "x", "input": {}}]),
        Message("user", tool_outcomes=[ToolOutcome("t", "r")]),
    ]
    p = AnthropicProvider(None, ROUTES, client=FakeClient(None))
    req = p.build_request("S", history, [], "default", history_rewritten=True)
    assert [b["type"] for b in req["messages"][1]["content"]] == ["text"]
    assert [b["type"] for b in req["messages"][3]["content"]] == ["thinking", "tool_use"]


def test_refusal_maps() -> None:
    client = FakeClient(response(stop="refusal"))
    out = AnthropicProvider(None, ROUTES, client=client).complete(
        system="S", messages=[Message("user", text="x")], tools=[])
    assert out.stop is StopReason.REFUSAL


def test_missing_key_is_clear_error() -> None:
    p = AnthropicProvider(None, ROUTES)
    assert p.health()[0] is False
    with pytest.raises(ProviderNotConfigured):
        p.complete(system="S", messages=[Message("user", text="x")], tools=[])
