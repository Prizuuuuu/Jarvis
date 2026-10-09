"""Ollama request/response mapping with a fake transport (no Ollama needed)."""

from typing import Any

import pytest

from jarvis.app import build_runtime
from jarvis.config import Config
from jarvis.errors import ProviderError
from jarvis.providers.llm.base import Message, StopReason, ToolCall, ToolOutcome, ToolSpec
from jarvis.providers.llm.ollama_provider import OllamaProvider

ROUTES = {"default": {"model": "qwen3.5:4b", "think": False}, "reasoning": {"model": "qwen3.5:4b", "think": True}}
TOOLS = [ToolSpec("read_note", "read", {"type": "object", "properties": {"path": {"type": "string"}}})]


class FakeOllama(OllamaProvider):
    def __init__(self, replies: list[Any]) -> None:
        super().__init__("http://127.0.0.1:11434", ROUTES)
        self.replies = replies
        self.sent: list[tuple[str, Any]] = []

    def _request(self, path: str, payload: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        self.sent.append((path, payload))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_request_shape() -> None:
    p = FakeOllama([])
    req = p.build_request("SYS", [Message("user", text="hola")], TOOLS, "reasoning")
    assert req["model"] == "qwen3.5:4b" and req["stream"] is False and req["think"] is True
    assert req["messages"][0] == {"role": "system", "content": "SYS"}
    assert req["messages"][1] == {"role": "user", "content": "hola"}
    assert req["tools"][0]["function"]["name"] == "read_note"
    assert req["options"]["num_ctx"] == 8192


def test_tool_results_are_matched_by_name() -> None:
    history = [
        Message("user", text="lee X"),
        Message("assistant", tool_calls=[ToolCall("ollama_1", "read_note", {"path": "X.md"})]),
        Message("user", tool_outcomes=[ToolOutcome("ollama_1", "nope", is_error=True)]),
    ]
    msgs = FakeOllama([]).build_request("S", history, TOOLS, "default")["messages"]
    assert msgs[2]["tool_calls"][0]["function"] == {"name": "read_note", "arguments": {"path": "X.md"}}
    assert msgs[3] == {"role": "tool", "tool_name": "read_note", "content": "ERROR: nope"}


def test_parse_tool_call_with_string_arguments() -> None:
    p = FakeOllama([])
    call = {"function": {"name": "read_note", "arguments": '{"path": "X.md"}'}}
    out = p.parse_response({
        "model": "qwen3.5:4b",
        "message": {"role": "assistant", "content": "", "tool_calls": [call]},
        "prompt_eval_count": 7, "eval_count": 3,
    })
    assert out.stop is StopReason.TOOL_USE
    assert out.tool_calls[0].name == "read_note" and out.tool_calls[0].input == {"path": "X.md"}
    assert out.usage.input_tokens == 7


def test_length_stop() -> None:
    out = FakeOllama([]).parse_response({"message": {"content": "abc"}, "done_reason": "length"})
    assert out.stop is StopReason.MAX_TOKENS


def test_health_reports_missing_model_and_down_server() -> None:
    assert FakeOllama([{"models": [{"name": "qwen3.5:4b"}]}]).health()[0] is True
    ok, detail = FakeOllama([{"models": []}]).health()
    assert not ok and "ollama pull qwen3.5:4b" in detail
    assert FakeOllama([ProviderError("down")]).health()[0] is False


def test_full_agent_turn_with_tool(config: Config) -> None:
    llm = FakeOllama([
        {"model": "qwen3.5:4b", "message": {"content": "", "tool_calls": [
            {"function": {"name": "read_note", "arguments": {"path": "Proyectos/X.md"}}}]}},
        {"model": "qwen3.5:4b", "message": {"content": "X está en curso."}, "done_reason": "stop"},
    ])
    rt = build_runtime(config, llm=llm)
    reply = rt.agent.run("¿cómo va X?")
    assert reply.text == "X está en curso." and reply.tools_used == ["read_note"]
    second = llm.sent[1][1]["messages"]
    assert second[-1]["role"] == "tool" and "Proyecto X" in second[-1]["content"]


def test_unreachable_server_is_friendly(config: Config) -> None:
    rt = build_runtime(config, llm=FakeOllama([ProviderError("down")]))
    with pytest.raises(ProviderError):
        rt.agent.run("hola")
    assert rt.session.messages == []
