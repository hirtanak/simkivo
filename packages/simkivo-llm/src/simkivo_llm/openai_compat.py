"""OpenAI-compatible Chat Completions backend (local servers such as mlx-lm, vLLM, llama-server).

Talks to `<base_url>/chat/completions` with tool calling. The server is on the site, so the provider
is local (allowed offline) and free. Streaming is not used: one request per turn, then the whole
answer is handed out as one text event, which keeps the provider independent of each server's
streaming quirks.
"""

from __future__ import annotations

import base64
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from .base import ChatResponse, LLMError, LLMProvider, Message, StreamEvent, ToolCall, Usage

DEFAULT_BASE_URL = "http://localhost:8000/v1"


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(self, model: str, base_url: str = DEFAULT_BASE_URL, max_tokens: int | None = 8192,
                 timeout: float = 600.0, api_key: str | None = None,
                 client: httpx.AsyncClient | None = None) -> None:
        super().__init__(model)
        # servers that check prompt + max_tokens against the context refuse a too large cap
        self.max_tokens = max_tokens
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
        self._client = client or httpx.AsyncClient(base_url=base_url.rstrip("/") + "/", timeout=timeout,
                                                   headers=headers)

    def _payload(self, messages, tools, system, options) -> dict[str, Any]:
        msgs: list[dict[str, Any]] = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.extend(_with_pictures(messages))
        payload: dict[str, Any] = {"model": self.model, "messages": msgs, "stream": False}
        if self.max_tokens:
            payload["max_tokens"] = self.max_tokens
        if "temperature" in options:
            payload["temperature"] = options.pop("temperature")
        if tools:
            payload["tools"] = [
                {"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in tools
            ]
        return payload

    def _response(self, data: dict[str, Any]) -> ChatResponse:
        choice = (data.get("choices") or [{}])[0]
        m = choice.get("message") or {}
        calls = [
            ToolCall(id=c.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                     name=c["function"]["name"], arguments=_args(c["function"].get("arguments")))
            for c in m.get("tool_calls") or []
        ]
        u = data.get("usage") or {}
        return ChatResponse(
            message=Message(role="assistant", content=m.get("content") or "", tool_calls=calls),
            model=data.get("model", self.model),
            usage=Usage(input_tokens=u.get("prompt_tokens", 0), output_tokens=u.get("completion_tokens", 0)),
            stop_reason="tool_use" if calls else choice.get("finish_reason"),
        )

    async def chat(self, messages, tools=None, system=None, **options) -> ChatResponse:
        payload = self._payload(messages, tools, system, options)
        try:
            r = await self._client.post("chat/completions", json=payload)
        except httpx.HTTPError as e:
            raise LLMError(f"openai_compat unreachable at {self._client.base_url}: {e}") from e
        _raise_for(r)
        return self._response(r.json())

    async def stream(self, messages, tools=None, system=None, **options) -> AsyncIterator[StreamEvent]:
        resp = await self.chat(messages, tools, system, **options)
        if resp.message.content:
            yield StreamEvent(type="text", text=resp.message.content)
        yield StreamEvent(type="done", response=resp)

    async def health(self) -> bool:
        try:
            return (await self._client.get("models")).status_code == 200
        except httpx.HTTPError:
            return False

    async def list_models(self) -> list[str]:
        try:
            r = await self._client.get("models")
        except httpx.HTTPError as e:
            raise LLMError(f"openai_compat unreachable at {self._client.base_url}: {e}") from e
        _raise_for(r)
        return [m["id"] for m in r.json().get("data", [])]

    async def aclose(self) -> None:
        await self._client.aclose()


def _with_pictures(messages: list[Message]) -> list[dict[str, Any]]:
    """Chat Completions messages; a tool result's pictures follow the tool messages of that turn
    as a user message (tool messages carry text only)."""
    out: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    for m in messages:
        if m.role != "tool" and pending:
            out.append({"role": "user", "content": pending})
            pending = []
        out.append(_to_openai(m))
        for im in m.images:
            url = f"data:{im.media_type};base64,{base64.b64encode(im.data).decode()}"
            pending += [{"type": "text", "text": f"(picture returned by {m.name})"},
                        {"type": "image_url", "image_url": {"url": url}}]
    if pending:
        out.append({"role": "user", "content": pending})
    return out


def _to_openai(m: Message) -> dict[str, Any]:
    d: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.tool_calls:
        d["tool_calls"] = [
            {"id": c.id, "type": "function",
             "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)}}
            for c in m.tool_calls
        ]
    if m.role == "tool":
        d["tool_call_id"] = m.tool_call_id
        if m.name:
            d["name"] = m.name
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
            body = r.json()
            err = body.get("error", body)
            msg = err.get("message", err) if isinstance(err, dict) else err
        except ValueError:
            msg = r.text
        kind = " server error" if r.status_code >= 500 else ""
        raise LLMError(f"openai_compat HTTP {r.status_code}{kind}: {msg}")
