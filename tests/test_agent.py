import pytest

from jarvis.app import build_runtime
from jarvis.config import Config
from jarvis.core.session import SessionState
from jarvis.errors import ProviderError
from jarvis.events import EventType
from jarvis.providers.llm.base import LLMResponse, Message, StopReason, ToolCall
from jarvis.providers.llm.scripted import ScriptedProvider


def end(text: str) -> LLMResponse:
    return LLMResponse(text, [], StopReason.END, "scripted")


def call(name: str, **inp: object) -> LLMResponse:
    return LLMResponse("", [ToolCall(f"id_{name}", name, dict(inp))], StopReason.TOOL_USE, "scripted")


def test_plain_answer(config: Config) -> None:
    llm = ScriptedProvider([end("Hola.")])
    rt = build_runtime(config, llm=llm)
    reply = rt.agent.run("hola")
    assert reply.text == "Hola."
    assert rt.session.state is SessionState.IDLE
    assert [m.role for m in rt.session.messages] == ["user", "assistant"]
    assert "[contexto] ahora:" in rt.session.messages[0].text


def test_tool_round_trip(config: Config) -> None:
    def answer(messages: list[Message]) -> LLMResponse:
        outcome = messages[-1].tool_outcomes[0]
        assert outcome.call_id == "id_read_note" and "Proyecto X" in outcome.content
        return end("El proyecto X está en curso.")

    llm = ScriptedProvider([call("read_note", path="Proyectos/X.md"), answer])
    rt = build_runtime(config, llm=llm)
    events: list[EventType] = []
    rt.bus.subscribe(lambda e: events.append(e.type))
    reply = rt.agent.run("¿cómo va X?")
    assert reply.tools_used == ["read_note"]
    assert reply.text == "El proyecto X está en curso."
    assert EventType.TOOL_CALLED in events and EventType.AGENT_FINISHED in events


def test_tool_error_is_reported_to_model_not_raised(config: Config) -> None:
    def answer(messages: list[Message]) -> LLMResponse:
        assert messages[-1].tool_outcomes[0].is_error
        return end("No puedo acceder a eso.")

    rt = build_runtime(config, llm=ScriptedProvider([call("read_note", path="../../x"), answer]))
    assert rt.agent.run("lee ../../x").text == "No puedo acceder a eso."


def test_system_prompt_and_tools_are_frozen_across_turns(config: Config) -> None:
    llm = ScriptedProvider([end("a"), end("b")])
    rt = build_runtime(config, llm=llm)
    rt.agent.run("uno")
    rt.agent.run("dos")
    assert llm.calls[0]["system"] == llm.calls[1]["system"]
    assert llm.calls[0]["tools"] == llm.calls[1]["tools"]
    assert "untrusted_data" in str(llm.calls[0]["system"])


def test_max_iterations_stops_loop(config: Config) -> None:
    config.raw["agent"]["max_tool_iterations"] = 3
    llm = ScriptedProvider([call("get_current_time")] * 3)
    rt = build_runtime(config, llm=llm)
    reply = rt.agent.run("bucle")
    assert reply.stopped_early
    assert rt.session.messages[-1].role == "assistant"


def test_refusal(config: Config) -> None:
    llm = ScriptedProvider([LLMResponse("", [], StopReason.REFUSAL, "scripted")])
    rt = build_runtime(config, llm=llm)
    assert rt.agent.run("x").text == "No puedo ayudar con esa petición."


def test_provider_error_rolls_back_turn(config: Config) -> None:
    def fail(_: list[Message]) -> LLMResponse:
        raise ProviderError("down")

    llm = ScriptedProvider([end("ok"), fail])
    rt = build_runtime(config, llm=llm)
    rt.agent.run("primero")
    with pytest.raises(ProviderError):
        rt.agent.run("segundo")
    assert len(rt.session.messages) == 2
    assert rt.session.state is SessionState.ERROR


def test_history_window_cuts_on_turn_boundaries(config: Config) -> None:
    config.raw["agent"]["history_turns"] = 2
    llm = ScriptedProvider([end("1"), call("get_current_time"), end("2"), end("3")])
    rt = build_runtime(config, llm=llm)
    for text in ("a", "b", "c"):
        rt.agent.run(text)
    last = llm.calls[-1]
    sent = last["messages"]
    assert last["history_rewritten"] is True
    assert sent[0].role == "user" and not sent[0].tool_outcomes and sent[0].text.endswith("b")
    assert len(sent) == 5  # b, tool_use, tool_result, "2", c
