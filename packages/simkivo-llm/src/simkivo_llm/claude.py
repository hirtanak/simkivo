"""Claude API backend (online). Needs `simkivo-llm[anthropic]` and an API key from the SDK's usual
chain (ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile).

Conversations are stored provider-neutrally, but Claude returns content blocks (thinking with
signatures, tool_use, fallback markers) that must go back unchanged on the next request. They
travel in `Message.raw` and are replayed as-is for assistant turns this provider produced; any
other assistant turn is rebuilt from its text and tool calls.

On Opus 5.5 / Sonnet 5.5 a declined request is re-run on the fallback model the server picks
(`fallbacks: "default"`); if the whole chain declines, the reply says so instead of failing.
"""

from __future__ import annotations

import base64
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

DEFAULT_MODEL = "claude-opus-5-5"
# USD per 1M tokens (input, output, cache read); cache writes cost 1.25 x input
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
MODELS = list(PRICES)
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# Haiku has no server-side fallback
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}


def pricing_for(model: str) -> Pricing:
    i, o, r = PRICES.get(model, PRICES[DEFAULT_MODEL])
    return Pricing(input=i, output=o, cache_read=r, cache_write=i * 1.25)


def to_anthropic(messages: list[Message], provider: str = "anthropic") -> list[dict[str, Any]]:
    """Neutral messages -> Messages API turns. Tool results of one assistant turn go back together
    in a single user message (splitting them teaches the model to stop calling tools in parallel)."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content or "(empty)"}
            if m.images:  # pictures go inside the tool result
                block["content"] = [{"type": "text", "text": m.content or "(empty)"}] + [
                    {"type": "image", "source": {"type": "base64", "media_type": im.media_type,
                                                 "data": base64.b64encode(im.data).decode()}}
                    for im in m.images]
            if m.content.startswith("error:"):
                block["is_error"] = True
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                    and all(b.get("type") == "tool_result" for b in out[-1]["content"]):
                out[-1]["content"].append(block)
            else:
                out.append({"role": "user", "content": [block]})
        elif m.role == "assistant":
            if m.raw is not None and m.raw_provider == provider:
                content: Any = m.raw  # replay unchanged (thinking signatures, fallback markers)
            else:
                content = ([{"type": "text", "text": m.content}] if m.content else []) + [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                    for c in m.tool_calls]
            if content:
                out.append({"role": "assistant", "content": content})
        elif m.role == "user":
            out.append({"role": "user", "content": m.content})
        # role "system" inside the history is not used by the chat service
    return out


def _dump(block: Any) -> dict[str, Any]:
    return block.model_dump(mode="json", exclude_none=True) if hasattr(block, "model_dump") else dict(block)


class AnthropicProvider(LLMProvider):
    name = "anthropic"
    online = True

    def __init__(self, model: str = DEFAULT_MODEL, effort: str | None = "medium",
                 max_tokens: int = 16000, timeout: float = 600.0, client: Any = None) -> None:
        super().__init__(model)
        self.effort, self.max_tokens = effort, max_tokens
        self.pricing = pricing_for(model)
        if client is None:
            try:
                from anthropic import AsyncAnthropic
            except ImportError as e:  # pragma: no cover - depends on the install
                raise LLMError("the Claude API needs the anthropic package: "
                               "pip install 'simkivo-llm[anthropic]'") from e
            client = AsyncAnthropic(timeout=timeout)
        self._client = client

    def _request(self, messages, tools, system) -> dict[str, Any]:
        req: dict[str, Any] = {
            "model": self.model, "max_tokens": self.max_tokens,
            "messages": to_anthropic(messages, self.name),
            # automatic caching: tools + system + history are a stable prefix between turns
            "cache_control": {"type": "ephemeral"},
        }
        if system:
            req["system"] = system
        if tools:
            req["tools"] = [{"name": t.name, "description": t.description,
                             "input_schema": t.parameters} for t in tools]
        if self.effort:
            req["output_config"] = {"effort": self.effort}
        if self.model in FALLBACK_MODELS:
            req["betas"] = [FALLBACK_BETA]
            req["fallbacks"] = "default"
        return req

    async def chat(self, messages: list[Message], tools: list[ToolSpec] | None = None,
                   system: str | None = None, **options: Any) -> ChatResponse:
        req = self._request(messages, tools, system)
        try:
            resp = await self._client.beta.messages.create(**req)
        except Exception as e:  # mapped to LLMError with a readable cause
            raise LLMError(_explain(e)) from e
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            cat = getattr(details, "category", None)
            text = (text + "\n\n" if text else "") + (
                f"(Claude declined this request{f' [{cat}]' if cat else ''}. Rephrase it, or use a "
                "local model for this chat.)")
            calls = []
        u = resp.usage
        cached = u.cache_read_input_tokens or 0
        written = u.cache_creation_input_tokens or 0
        usage = Usage(input_tokens=u.input_tokens + cached + written, output_tokens=u.output_tokens,
                      cache_read_tokens=cached, cache_write_tokens=written)
        msg = Message(role="assistant", content=text, tool_calls=calls,
                      raw=[_dump(b) for b in resp.content], raw_provider=self.name)
        return ChatResponse(message=msg, model=resp.model, usage=usage, stop_reason=resp.stop_reason)

    async def stream(self, messages: list[Message], tools: list[ToolSpec] | None = None,
                     system: str | None = None, **options: Any) -> AsyncIterator[StreamEvent]:
        # the chat service shows whole turns; a single event keeps the interface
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
    """Typed SDK errors -> a message for the chat; details stay in the exception chain."""
    kind = type(e).__name__
    status = getattr(e, "status_code", None)
    if kind == "AuthenticationError" or status == 401:
        return "Claude API: authentication failed (set ANTHROPIC_API_KEY on the server)"
    if kind == "PermissionDeniedError" or status == 403:
        return "Claude API: this key may not use the model"
    if kind == "RateLimitError" or status == 429:
        return "Claude API: rate limited; try again in a minute"
    if kind in ("APIConnectionError", "APITimeoutError"):
        return "Claude API: cannot reach api.anthropic.com (no internet access from the server?)"
    if kind == "BadRequestError" or status == 400:
        return f"Claude API rejected the request: {getattr(e, 'message', e)}"
    if status and status >= 500:
        return f"Claude API: server error {status}; try again"
    return f"Claude API: {kind}: {e}"
