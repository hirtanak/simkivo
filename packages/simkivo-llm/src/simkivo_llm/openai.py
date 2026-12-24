"""OpenAI API backend (online), on the Responses API. Needs `simkivo-llm[openai]` and OPENAI_API_KEY.

Like the Claude backend, conversations are stored provider-neutrally. The output items of a turn
(reasoning with its encrypted content, function calls) travel in `Message.raw` and are replayed
unchanged for assistant turns this provider produced, so reasoning carries across tool calls even
though nothing is stored on OpenAI's side (store=False).
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from typing import Any

from .base import (
    ChatResponse,
    LLMError,
    LLMProvider,
    Message,
    Pricing,
    StreamEvent,
    ToolCall,
    ToolSpec,
    Usage,
)

DEFAULT_MODEL = "gpt-6.2-sol"
# USD per 1M tokens (input, output, cached input). Published figures disagreed when this was
# written (2026-12); these are the higher ones, so budgets err on the safe side.
PRICES: dict[str, tuple[float, float, float]] = {
    "gpt-6.2-astra": (8.00, 40.00, 0.40),
    "gpt-6.2-sol": (2.00, 10.00, 0.10),
}
MODELS = list(PRICES)


def pricing_for(model: str) -> Pricing:
    i, o, r = PRICES.get(model, PRICES["gpt-6.2-astra"])  # unknown model: the dearest price
    return Pricing(input=i, output=o, cache_read=r)


def to_openai(messages: list[Message], provider: str = "openai") -> list[dict[str, Any]]:
    """Neutral messages -> Responses API input items."""
    out: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []  # pictures of tool results, sent after the outputs
    for m in messages:
        if m.role != "tool" and pending:
            out.append({"role": "user", "content": pending})
            pending = []
        if m.role == "tool":
            out.append({"type": "function_call_output", "call_id": m.tool_call_id,
                        "output": m.content or "(empty)"})
            for im in m.images:
                pending += [{"type": "input_text", "text": f"(picture returned by {m.name})"},
                            {"type": "input_image", "image_url": _data_url(im)}]
        elif m.role == "assistant":
            if m.raw is not None and m.raw_provider == provider:
                out.extend(m.raw)  # replay unchanged (reasoning items, function calls)
                continue
            if m.content:
                out.append({"role": "assistant", "content": m.content})
            out.extend({"type": "function_call", "call_id": c.id, "name": c.name,
                        "arguments": json.dumps(c.arguments, ensure_ascii=False)} for c in m.tool_calls)
        elif m.role == "user":
            out.append({"role": "user", "content": m.content})
    if pending:
        out.append({"role": "user", "content": pending})
    return out


def _data_url(im: Any) -> str:
    return f"data:{im.media_type};base64,{base64.b64encode(im.data).decode()}"


def _dump(item: Any) -> dict[str, Any]:
    d = item.model_dump(mode="json", exclude_none=True) if hasattr(item, "model_dump") else dict(item)
    d.pop("status", None)  # output-only field; the API refuses it on input for some item types
    return d


class OpenAIProvider(LLMProvider):
    name = "openai"
    online = True

    def __init__(self, model: str = DEFAULT_MODEL, effort: str | None = "medium",
                 max_tokens: int = 16000, timeout: float = 600.0, client: Any = None) -> None:
        super().__init__(model)
        self.effort, self.max_tokens = effort, max_tokens
        self.pricing = pricing_for(model)
        if client is None:
            try:
                from openai import AsyncOpenAI
            except ImportError as e:  # pragma: no cover - depends on the install
                raise LLMError("the OpenAI API needs the openai package: "
                               "pip install 'simkivo-llm[openai]'") from e
            client = AsyncOpenAI(timeout=timeout)
        self._client = client

    def _request(self, messages, tools, system) -> dict[str, Any]:
        req: dict[str, Any] = {
            "model": self.model, "input": to_openai(messages, self.name),
            "max_output_tokens": self.max_tokens, "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        if system:
            req["instructions"] = system
        if tools:
            # strict mode would need every property required; the tool schemas have optional ones
            req["tools"] = [{"type": "function", "name": t.name, "description": t.description,
                             "parameters": t.parameters, "strict": False} for t in tools]
        if self.effort:
            req["reasoning"] = {"effort": self.effort}
        return req

    async def chat(self, messages: list[Message], tools: list[ToolSpec] | None = None,
                   system: str | None = None, **options: Any) -> ChatResponse:
        try:
            resp = await self._client.responses.create(**self._request(messages, tools, system))
        except Exception as e:  # mapped to LLMError with a readable cause
            raise LLMError(_explain(e)) from e
        text, calls = [], []
        for item in resp.output:
            if item.type == "message":
                text += [c.text for c in item.content if getattr(c, "type", "") == "output_text"]
            elif item.type == "function_call":
                try:
                    args = json.loads(item.arguments or "{}")
                except json.JSONDecodeError:
                    args = {"_unparsed": item.arguments}
                calls.append(ToolCall(item.call_id, item.name, args if isinstance(args, dict) else {}))
        u = resp.usage
        cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0
        usage = Usage(input_tokens=u.input_tokens, output_tokens=u.output_tokens, cache_read_tokens=cached)
        msg = Message(role="assistant", content="".join(text), tool_calls=calls,
                      raw=[_dump(i) for i in resp.output], raw_provider=self.name)
        stop = getattr(getattr(resp, "incomplete_details", None), "reason", None) or resp.status
        return ChatResponse(message=msg, model=resp.model, usage=usage, stop_reason=stop)

    async def stream(self, messages: list[Message], tools: list[ToolSpec] | None = None,
                     system: str | None = None, **options: Any) -> AsyncIterator[StreamEvent]:
        resp = await self.chat(messages, tools, system, **options)
        if resp.message.content:
            yield StreamEvent(type="text", text=resp.message.content)
        yield StreamEvent(type="done", response=resp)

    async def list_models(self) -> list[str]:
        return MODELS

    async def aclose(self) -> None:
        close = getattr(self._client, "close", None)
        if close:
            await close()


def _explain(e: Exception) -> str:
    kind = type(e).__name__
    status = getattr(e, "status_code", None)
    if kind == "AuthenticationError" or status == 401:
        return "OpenAI API: authentication failed (set OPENAI_API_KEY on the server)"
    if kind == "PermissionDeniedError" or status == 403:
        return "OpenAI API: this key may not use the model"
    if getattr(e, "code", None) in ("insufficient_quota", "credit_balance_exhausted") or \
            "insufficient_quota" in str(e):
        return "OpenAI API: the account has no credits left (add credits in the OpenAI billing settings)"
    if kind == "RateLimitError" or status == 429:
        return "OpenAI API: rate limited; try again in a minute"
    if kind in ("APIConnectionError", "APITimeoutError"):
        return "OpenAI API: cannot reach api.openai.com (no internet access from the server?)"
    if kind == "BadRequestError" or status == 400:
        return f"OpenAI API rejected the request: {getattr(e, 'message', e)}"
    if status and status >= 500:
        return f"OpenAI API: server error {status}; try again"
    return f"OpenAI API: {kind}: {e}"
