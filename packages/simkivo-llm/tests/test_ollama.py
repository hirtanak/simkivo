import json

import httpx
import pytest
from simkivo_llm import (
    Message,
    ModeError,
    Pricing,
    Tool,
    ToolSpec,
    Usage,
    create_provider,
    run_tools,
)
from simkivo_llm.ollama import OllamaProvider


def provider(handler) -> OllamaProvider:
    client = httpx.AsyncClient(base_url="http://studio:11434", transport=httpx.MockTransport(handler))
    return OllamaProvider(model="m", client=client)


async def test_chat_payload_and_tool_calls():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={
            "model": "m", "done": True, "done_reason": "stop",
            "message": {"role": "assistant", "content": "",
                        "tool_calls": [{"function": {"name": "f", "arguments": {"x": 1}}}]},
            "prompt_eval_count": 12, "eval_count": 3,
        })

    p = provider(handler)
    spec = ToolSpec("f", "d", {"type": "object", "properties": {"x": {"type": "integer"}}})
    r = await p.chat([Message(role="user", content="hi")], tools=[spec], system="sys",
                     temperature=0.1)
    assert seen["messages"][0] == {"role": "system", "content": "sys"}
    assert seen["tools"][0]["function"]["name"] == "f"
    assert seen["options"]["temperature"] == 0.1
    assert seen["options"]["num_predict"] == 16000  # bounded answers by default
    assert seen["stream"] is False
    assert r.message.tool_calls[0].name == "f" and r.message.tool_calls[0].arguments == {"x": 1}
    assert r.stop_reason == "tool_use"
    assert (r.usage.input_tokens, r.usage.output_tokens) == (12, 3)


async def test_stream_text_and_done():
    lines = [
        {"message": {"role": "assistant", "content": "Hel"}, "done": False},
        {"message": {"role": "assistant", "content": "lo"}, "done": False},
        {"model": "m", "message": {"role": "assistant", "content": ""}, "done": True,
         "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 2},
    ]
    body = "\n".join(json.dumps(x) for x in lines).encode()
    p = provider(lambda req: httpx.Response(200, content=body))
    events = [e async for e in p.stream([Message(role="user", content="hi")])]
    assert "".join(e.text for e in events if e.type == "text") == "Hello"
    assert events[-1].type == "done"
    assert events[-1].response.message.content == "Hello"
    assert events[-1].response.usage.output_tokens == 2


async def test_missing_model_error():
    p = provider(lambda req: httpx.Response(404, json={"error": "model 'm' not found"}))
    with pytest.raises(Exception, match="ollama pull"):
        await p.chat([Message(role="user", content="hi")])


async def test_run_tools_loop_with_approval():
    replies = iter([
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "submit", "arguments": {"n": 4}}}]}, "done": True},
        {"message": {"role": "assistant", "content": "done: rejected"}, "done": True},
    ])
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=next(replies))

    called = []
    tool = Tool(ToolSpec("submit", "", {"type": "object"}), lambda n: called.append(n),
                needs_approval=True)
    res = await run_tools(provider(handler), [Message(role="user", content="go")], [tool],
                          approve=lambda call: False)
    assert called == []  # rejected
    tool_msg = sent[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and "rejected" in tool_msg["content"]
    assert tool_msg["tool_name"] == "submit"
    assert res.text == "done: rejected" and res.steps == 2


def test_registry_and_pricing(monkeypatch):
    monkeypatch.setenv("SIMKIVO_OLLAMA_URL", "http://ollama.example:11434")
    p = create_provider({"type": "ollama", "model": "x"})
    url = p._client.base_url
    assert (url.scheme, url.host, url.port) == ("http", "ollama.example", 11434)
    monkeypatch.delenv("SIMKIVO_LLM_MODE", raising=False)  # default: offline
    with pytest.raises(ModeError):
        create_provider({"type": "anthropic", "model": "x"})
    cost = Pricing(input=4, output=20, cache_read=0.2).cost(
        Usage(input_tokens=20_000, output_tokens=2_000, cache_read_tokens=15_000))
    assert cost == pytest.approx((5_000 * 4 + 15_000 * 0.2 + 2_000 * 20) / 1e6)


async def test_run_tools_rejects_schema_violation_then_retries():
    replies = iter([
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "submit", "arguments": {"solver": "OpenFOAM"}}}]}, "done": True},
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "submit", "arguments": {"solver": "openfoam"}}}]}, "done": True},
        {"message": {"role": "assistant", "content": "ok"}, "done": True},
    ])
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=next(replies))

    called = []
    schema = {"type": "object", "required": ["solver"],
              "properties": {"solver": {"type": "string", "enum": ["openfoam", "openradioss"]}}}
    tool = Tool(ToolSpec("submit", "", schema), lambda solver: called.append(solver))
    res = await run_tools(provider(handler), [Message(role="user", content="go")], [tool])
    assert "invalid arguments" in sent[1]["messages"][-1]["content"]
    assert called == ["openfoam"] and res.steps == 3
