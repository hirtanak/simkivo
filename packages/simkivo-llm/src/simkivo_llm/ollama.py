"""Ollama backend (native /api/chat, tool calling, NDJSON streaming)."""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .base import (
    ChatResponse,
    LLMError,
    LLMProvider,
    Message,
    StreamEvent,
    ToolCall,
    Usage,
)

DEFAULT_BASE_URL = "http://localhost:11434"


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(
        self,
        model: str,
        base_url: str = DEFAULT_BASE_URL,
        num_ctx: int | None = 16384,
        max_tokens: int | None = 16000,
        keep_alive: str | None = "10m",
        timeout: float = 600.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(model)
        self.num_ctx = num_ctx
        # caps one answer (num_predict): a model stuck repeating itself otherwise generates
        # until the HTTP timeout, which looks like an unreachable server
        self.max_tokens = max_tokens
        self.keep_alive = keep_alive
        self._client = client or httpx.AsyncClient(base_url=base_url, timeout=timeout)

    # -- request/response conversion -------------------------------------------------------

    def _payload(self, messages, tools, system, stream, options) -> dict[str, Any]:
        msgs: list[dict[str, Any]] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(_with_pictures(messages))
        opts = {"num_ctx": self.num_ctx} if self.num_ctx else {}
        if self.max_tokens:
            opts["num_predict"] = self.max_tokens
        if "temperature" in options:
            opts["temperature"] = options.pop("temperature")
        payload: dict[str, Any] = {"model": self.model, "messages": msgs, "stream": stream}
        if opts:
            payload["options"] = opts
        if tools:
            payload["tools"] = [
                {"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ]
        if self.keep_alive:
            payload["keep_alive"] = self.keep_alive
        if "think" in options:  # reasoning models (qwen3, gpt-oss, ...)
            payload["think"] = options.pop("think")
        return payload

    def _response(self, data: dict[str, Any], content: str | None = None) -> ChatResponse:
        m = data.get("message") or {}
        calls = [
            ToolCall(
                id=c.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                name=c["function"]["name"],
                arguments=_args(c["function"].get("arguments")),
            )
            for c in m.get("tool_calls") or []
        ]
        return ChatResponse(
            message=Message(role="assistant",
                            content=content if content is not None else m.get("content", ""),
                            tool_calls=calls),
            model=data.get("model", self.model),
            usage=Usage(input_tokens=data.get("prompt_eval_count", 0),
                        output_tokens=data.get("eval_count", 0)),
            stop_reason="tool_use" if calls else data.get("done_reason"),
        )

    # -- API ------------------------------------------------------------------------------

    async def chat(self, messages, tools=None, system=None, **options) -> ChatResponse:
        payload = self._payload(messages, tools, system, False, options)
        try:
            r = await self._client.post("/api/chat", json=payload)
        except httpx.HTTPError as e:
            raise LLMError(f"ollama unreachable at {self._client.base_url}: {e}") from e
        _raise_for(r)
        return self._response(r.json())

    async def stream(self, messages, tools=None, system=None, **options) -> AsyncIterator[StreamEvent]:
        payload = self._payload(messages, tools, system, True, options)
        text: list[str] = []
        tool_calls: list[dict] = []
        try:
            async with self._client.stream("POST", "/api/chat", json=payload) as r:
                if r.status_code >= 400:
                    await r.aread()
                    _raise_for(r)
                async for line in r.aiter_lines():
                    if not line.strip():
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise LLMError(f"ollama: {chunk['error']}")
                    m = chunk.get("message") or {}
                    tool_calls.extend(m.get("tool_calls") or [])
                    if delta := m.get("content"):
                        text.append(delta)
                        yield StreamEvent(type="text", text=delta)
                    if chunk.get("done"):
                        chunk["message"] = {"role": "assistant", "tool_calls": tool_calls}
                        yield StreamEvent(type="done",
                                          response=self._response(chunk, content="".join(text)))
        except httpx.HTTPError as e:
            raise LLMError(f"ollama unreachable at {self._client.base_url}: {e}") from e

    async def health(self) -> bool:
        try:
            r = await self._client.get("/api/tags")
            return r.status_code == 200
        except httpx.HTTPError:
            return False

    async def list_models(self) -> list[str]:
        try:
            r = await self._client.get("/api/tags")
        except httpx.HTTPError as e:
            raise LLMError(f"ollama unreachable at {self._client.base_url}: {e}") from e
        _raise_for(r)
        return [m["name"] for m in r.json().get("models", [])]

    async def aclose(self) -> None:
        await self._client.aclose()


def _with_pictures(messages: list[Message]) -> list[dict[str, Any]]:
    """Ollama messages; a tool result's pictures follow the tool messages of that turn as a user
    message with `images` (vision models read them, others ignore them)."""
    out: list[dict[str, Any]] = []
    pending: list[str] = []
    names: list[str] = []
    for m in messages:
        if m.role != "tool" and pending:
            out.append({"role": "user", "content": f"(pictures returned by {', '.join(names)})", "images": pending})
            pending, names = [], []
        out.append(_to_ollama(m))
        if m.images:
            pending += [base64.b64encode(im.data).decode() for im in m.images]
            names.append(m.name or "a tool")
    if pending:
        out.append({"role": "user", "content": f"(pictures returned by {', '.join(names)})", "images": pending})
    return out


def _to_ollama(m: Message) -> dict[str, Any]:
    d: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.tool_calls:
        d["tool_calls"] = [
            {"function": {"name": c.name, "arguments": c.arguments}} for c in m.tool_calls
        ]
    if m.role == "tool" and m.name:
        d["tool_name"] = m.name
    return d


def _args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"_raw": raw}
    return {}


def _raise_for(r: httpx.Response) -> None:
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", r.text)
        except ValueError:
            msg = r.text
        hint = " (run `ollama pull <model>`?)" if r.status_code == 404 else ""
        raise LLMError(f"ollama HTTP {r.status_code}: {msg}{hint}")
