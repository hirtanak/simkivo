import json

import httpx
import pytest
from simkivo_llm import LLMError, Message, ToolCall, ToolSpec, create_provider
from simkivo_llm.openai_compat import OpenAICompatProvider


def provider(handler) -> OpenAICompatProvider:
    client = httpx.AsyncClient(base_url="http://studio:8082/v1/", transport=httpx.MockTransport(handler))
    return OpenAICompatProvider(model="m", client=client, max_tokens=100)


async def test_chat_payload_and_tool_calls():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["path"] = req.url.path
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={
            "model": "m", "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            "choices": [{"finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "c1", "type": "function",
                                "function": {"name": "f", "arguments": "{\"x\": 1}"}}]}}],
        })

    p = provider(handler)
    spec = ToolSpec("f", "d", {"type": "object", "properties": {"x": {"type": "integer"}}})
    history = [Message(role="user", content="hi"),
               Message(role="assistant", tool_calls=[ToolCall("c0", "f", {"x": 0})]),
               Message(role="tool", content="ok", tool_call_id="c0", name="f")]
    r = await p.chat(history, tools=[spec], system="sys")
    assert seen["path"] == "/v1/chat/completions"
    assert seen["max_tokens"] == 100 and seen["stream"] is False
    assert seen["messages"][0] == {"role": "system", "content": "sys"}
    assert seen["messages"][2]["tool_calls"][0]["function"] == {"name": "f", "arguments": "{\"x\": 0}"}
    assert seen["messages"][3]["tool_call_id"] == "c0"
    assert seen["tools"][0]["function"]["name"] == "f"
    assert r.message.tool_calls[0].arguments == {"x": 1} and r.message.content == ""
    assert r.stop_reason == "tool_use"
    assert (r.usage.input_tokens, r.usage.output_tokens) == (12, 3)


async def test_stream_yields_text_then_done():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"role": "assistant", "content": "done"}}]})

    events = [e async for e in provider(handler).stream([Message(role="user", content="hi")])]
    assert [e.type for e in events] == ["text", "done"]
    assert events[1].response.message.content == "done"


async def test_http_error_message():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": {"message": "no such model"}})

    with pytest.raises(LLMError, match="404: no such model"):
        await provider(handler).chat([Message(role="user", content="hi")])


def test_local_kind_allowed_offline(monkeypatch):
    monkeypatch.setenv("SIMKIVO_OPENAI_COMPAT_URL", "http://studio:8082/v1")
    p = create_provider({"type": "openai_compat", "model": "m"}, mode="offline")
    assert isinstance(p, OpenAICompatProvider) and not p.online
    assert str(p._client.base_url) == "http://studio:8082/v1/"
