"""Anthropic Messages API provider (official `anthropic` SDK).

Request shape notes (current API, verified against the SDK installed here):
- Uses `client.beta.messages` because thinking block-binding controls and server-side
  fallbacks are beta features.
- Adaptive thinking + `effort` per route; thinking can't be disabled on Opus 5.5, so routes that
  need speed lower the effort or use a model without thinking (Haiku 4.5).
- The conversation is append-only. When the session window drops old turns, thinking blocks are
  stripped from replayed assistant turns, and `drop_block` is set as a safety net.
"""

from __future__ import annotations

import logging
from typing import Any

import anthropic

from jarvis.errors import ProviderError, ProviderNotConfigured
from jarvis.providers.llm.base import (
    LLMResponse,
    Message,
    StopReason,
    TextCallback,
    ToolCall,
    ToolSpec,
    Usage,
)

logger = logging.getLogger("jarvis.llm")

BETA_THINKING_BINDING = "thinking-binding-controls-2026-08-01"
BETA_FALLBACK = "server-side-fallback-2026-07-01"
_THINKING_TYPES = {"thinking", "redacted_thinking"}

_STOP_MAP = {
    "end_turn": StopReason.END,
    "stop_sequence": StopReason.END,
    "tool_use": StopReason.TOOL_USE,
    "max_tokens": StopReason.MAX_TOKENS,
    "refusal": StopReason.REFUSAL,
    "pause_turn": StopReason.PAUSE,
}


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        api_key: str | None,
        routes: dict[str, dict[str, Any]],
        timeout_seconds: float = 60.0,
        client: Any = None,
    ) -> None:
        self.routes = routes
        self._api_key = api_key
        self._timeout = timeout_seconds
        self._client = client

    def health(self) -> tuple[bool, str]:
        if not self._api_key and self._client is None:
            return False, "ANTHROPIC_API_KEY no configurada"
        route = self.routes.get("default", {})
        return True, f"model={route.get('model')}"

    @property
    def client(self) -> Any:
        if self._client is None:
            if not self._api_key:
                raise ProviderNotConfigured("missing ANTHROPIC_API_KEY")
            self._client = anthropic.Anthropic(api_key=self._api_key, timeout=self._timeout, max_retries=2)
        return self._client

    # --- request building ---------------------------------------------------------------------

    def build_request(
        self,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        route: str,
        history_rewritten: bool,
    ) -> dict[str, Any]:
        cfg = self.routes.get(route) or self.routes["default"]
        betas: list[str] = []
        # Reasoning blocks are bound to the prefix they were produced with. After the window drops
        # old turns, blocks from earlier turns no longer match; blocks of the current turn were
        # produced on the already-trimmed prefix and stay valid.
        current_turn = max(
            (i for i, m in enumerate(messages) if m.role == "user" and not m.tool_outcomes), default=0
        )
        wire = [
            self._to_wire(m, strip_thinking=history_rewritten and i < current_turn)
            for i, m in enumerate(messages)
        ]
        req: dict[str, Any] = {
            "model": cfg["model"],
            "max_tokens": int(cfg.get("max_tokens", 16000)),
            # Frozen system prompt; volatile context goes into user messages so the cache holds.
            "system": [{"type": "text", "text": system}],
            "messages": wire,
            "cache_control": {"type": "ephemeral"},
        }
        if tools:
            req["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in tools
            ]
        if cfg.get("thinking") == "adaptive":
            req["thinking"] = {
                "type": "adaptive",
                "block_binding": {"prefix_mismatch_behavior": "drop_block"},
            }
            betas.append(BETA_THINKING_BINDING)
        if cfg.get("effort"):
            req["output_config"] = {"effort": cfg["effort"]}
        if cfg.get("fallbacks"):
            req["fallbacks"] = cfg["fallbacks"]
            betas.append(BETA_FALLBACK)
        if betas:
            req["betas"] = betas
        return req

    @staticmethod
    def _to_wire(msg: Message, strip_thinking: bool) -> dict[str, Any]:
        if msg.role == "assistant":
            if msg.raw is not None:
                blocks = list(msg.raw)
                if strip_thinking:
                    blocks = [b for b in blocks if b.get("type") not in _THINKING_TYPES]
                return {"role": "assistant", "content": blocks}
            content: list[dict[str, Any]] = []
            if msg.text:
                content.append({"type": "text", "text": msg.text})
            content += [
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in msg.tool_calls
            ]
            return {"role": "assistant", "content": content}

        user_content: list[dict[str, Any]] = [
            {"type": "tool_result", "tool_use_id": o.call_id, "content": o.content, "is_error": o.is_error}
            for o in msg.tool_outcomes
        ]
        if msg.text:
            user_content.append({"type": "text", "text": msg.text})
        return {"role": "user", "content": user_content}

    # --- call ---------------------------------------------------------------------------------

    def complete(
        self,
        *,
        system: str,
        messages: list[Message],
        tools: list[ToolSpec],
        route: str = "default",
        history_rewritten: bool = False,
        on_text: TextCallback | None = None,
    ) -> LLMResponse:
        req = self.build_request(system, messages, tools, route, history_rewritten)
        try:
            response = self._stream(req, on_text) if on_text else self.client.beta.messages.create(**req)
        except anthropic.AuthenticationError as exc:
            raise ProviderNotConfigured(f"authentication failed: {exc.status_code}") from exc
        except anthropic.BadRequestError as exc:
            raise ProviderError(f"bad request: {exc.message}") from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError("rate limited") from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"api status {exc.status_code}") from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(f"connection error: {type(exc).__name__}") from exc
        return self.parse_response(response)

    def _stream(self, req: dict[str, Any], on_text: TextCallback) -> Any:
        """Token streaming (voice starts speaking on the first sentence).

        Tools use eager input streaming, so the SDK's tolerant parser may raise ValueError on JSON it
        cannot parse at all; that turn is re-issued (bounded) if no text was emitted yet. Inputs are
        validated by the ToolExecutor before any tool runs, and tools never run on max_tokens.
        """
        if req.get("tools"):
            req = {**req, "tools": [{**t, "eager_input_streaming": True} for t in req["tools"]]}
        for attempt in range(3):
            emitted = False
            try:
                with self.client.beta.messages.stream(**req) as stream:
                    for event in stream:
                        if event.type == "text" and event.text:
                            emitted = True
                            on_text(event.text)
                    return stream.get_final_message()
            except ValueError as exc:
                if emitted or attempt == 2:
                    raise ProviderError("model returned unparseable tool input") from exc
                logger.info("retrying turn after unparseable tool input")
        raise ProviderError("unreachable")

    @staticmethod
    def parse_response(response: Any) -> LLMResponse:
        texts: list[str] = []
        calls: list[ToolCall] = []
        raw: list[dict[str, Any]] = []
        for block in response.content:
            raw.append(block.model_dump(mode="json", exclude_none=True))
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(id=block.id, name=block.name, input=dict(block.input or {})))
        usage = getattr(response, "usage", None)
        return LLMResponse(
            text="".join(texts).strip(),
            tool_calls=calls,
            stop=_STOP_MAP.get(str(response.stop_reason), StopReason.END),
            model=str(getattr(response, "model", "")),
            usage=Usage(
                input_tokens=getattr(usage, "input_tokens", 0) or 0,
                output_tokens=getattr(usage, "output_tokens", 0) or 0,
                cache_read_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
                cache_write_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            ),
            raw=raw,
        )
