"""Local LLM via Ollama's native /api/chat (https://docs.ollama.com/capabilities/tool-calling).

Runs on this machine: no API key, no cost, nothing leaves the PC. Uses only the stdlib HTTP client.
Ollama tool calls carry no id and tool results are matched by `tool_name`, so ids are synthesised
here and mapped back when the conversation is replayed.
"""

from __future__ import annotations

import itertools
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any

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


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        routes: dict[str, dict[str, Any]],
        timeout_seconds: float = 120.0,
        num_ctx: int = 8192,
        keep_alive: str = "10m",
    ) -> None:
        # Only loopback by default: a remote URL would send vault content off the machine.
        self.base_url = base_url.rstrip("/")
        self.routes = routes
        self.timeout = timeout_seconds
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self._ids = itertools.count(1)

    # --- transport (overridden in tests) ------------------------------------------------------

    def _request(self, path: str, payload: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(  # noqa: S310 - URL comes from local config, not the model
            self.base_url + path, data=data, headers={"Content-Type": "application/json"},
            method="POST" if data is not None else "GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:  # noqa: S310
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 404:
                raise ProviderNotConfigured(f"ollama model not found: {body}") from exc
            raise ProviderError(f"ollama http {exc.code}: {body}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise ProviderError(f"ollama not reachable at {self.base_url}: {exc}") from exc

    def _stream(self, path: str, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """POST and yield one JSON object per NDJSON line (Ollama's streaming format)."""
        req = urllib.request.Request(  # noqa: S310 - URL comes from local config, not the model
            self.base_url + path, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                for line in resp:
                    if line.strip():
                        chunk = json.loads(line.decode("utf-8"))
                        if chunk.get("error"):
                            raise ProviderError(f"ollama stream error: {chunk['error']}")
                        yield chunk
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 404:
                raise ProviderNotConfigured(f"ollama model not found: {body}") from exc
            raise ProviderError(f"ollama http {exc.code}: {body}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise ProviderError(f"ollama not reachable at {self.base_url}: {exc}") from exc

    def warmup(self) -> None:
        """Load the model into VRAM now (an empty generate request), so the first question is fast.

        It is still unloaded after `keep_alive` of inactivity: warm-up is not "always loaded".
        """
        model = self.routes.get("default", {}).get("model")
        if model:
            self._request("/api/generate", {"model": model, "keep_alive": self.keep_alive}, timeout=300)

    # --- health -------------------------------------------------------------------------------

    def health(self) -> tuple[bool, str]:
        model = self.routes.get("default", {}).get("model", "?")
        try:
            tags = self._request("/api/tags", timeout=3)
        except Exception:
            return False, f"Ollama no responde en {self.base_url} (¿está abierto?)"
        installed = {m.get("name") for m in tags.get("models", [])}
        if model not in installed:
            return False, f"modelo {model} no descargado: ejecuta `ollama pull {model}`"
        return True, f"model={model} (local)"

    # --- request building ---------------------------------------------------------------------

    def build_request(self, system: str, messages: list[Message], tools: list[ToolSpec], route: str) -> dict[str, Any]:
        cfg = self.routes.get(route) or self.routes["default"]
        wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
        names: dict[str, str] = {}
        for msg in messages:
            if msg.role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": msg.text}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {"type": "function", "function": {"name": c.name, "arguments": c.input}}
                        for c in msg.tool_calls
                    ]
                    names.update({c.id: c.name for c in msg.tool_calls})
                wire.append(entry)
                continue
            for outcome in msg.tool_outcomes:
                content = f"ERROR: {outcome.content}" if outcome.is_error else outcome.content
                wire.append({"role": "tool", "tool_name": names.get(outcome.call_id, ""), "content": content})
            if msg.text:
                wire.append({"role": "user", "content": msg.text})

        req: dict[str, Any] = {
            "model": cfg["model"],
            "messages": wire,
            "stream": False,
            "think": bool(cfg.get("think", False)),
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": int(cfg.get("num_ctx", self.num_ctx))},
        }
        if tools:
            req["tools"] = [
                {"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": t.input_schema}}
                for t in tools
            ]
        return req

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
        # history_rewritten is irrelevant here: local models keep no prefix-bound state.
        request = self.build_request(system, messages, tools, route)
        if on_text is None:
            return self.parse_response(self._request("/api/chat", request))

        request["stream"] = True
        content: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        final: dict[str, Any] = {}
        for chunk in self._stream("/api/chat", request):
            message = chunk.get("message") or {}
            delta = message.get("content") or ""
            if delta:
                content.append(delta)
                on_text(delta)  # may raise to cancel; the HTTP stream is closed by the context manager
            tool_calls.extend(message.get("tool_calls") or [])
            if chunk.get("done"):
                final = chunk
        final = {**final, "message": {"content": "".join(content), "tool_calls": tool_calls}}
        return self.parse_response(final)

    def parse_response(self, data: dict[str, Any]) -> LLMResponse:
        message = data.get("message") or {}
        calls: list[ToolCall] = []
        for raw in message.get("tool_calls") or []:
            fn = raw.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):  # some models emit a JSON string
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            calls.append(ToolCall(id=f"ollama_{next(self._ids)}", name=str(fn.get("name", "")), input=dict(args)))
        if calls:
            stop = StopReason.TOOL_USE
        elif data.get("done_reason") == "length":
            stop = StopReason.MAX_TOKENS
        else:
            stop = StopReason.END
        return LLMResponse(
            text=str(message.get("content") or "").strip(),
            tool_calls=calls,
            stop=stop,
            model=str(data.get("model", "")),
            usage=Usage(
                input_tokens=int(data.get("prompt_eval_count") or 0),
                output_tokens=int(data.get("eval_count") or 0),
            ),
        )
