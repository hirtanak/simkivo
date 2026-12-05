from types import SimpleNamespace as NS

import pytest
from simkivo_llm import (
    LLMError,
    Message,
    ModeError,
    ToolCall,
    ToolSpec,
    allowed_kinds,
    create_provider,
)
from simkivo_llm.openai import OpenAIProvider, pricing_for, to_openai


class Item(NS):
    def model_dump(self, mode="json", exclude_none=True):
        return {k: (v.model_dump() if hasattr(v, "model_dump") else v) for k, v in vars(self).items()
                if v is not None}


class FakeResponses:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    async def create(self, **req):
        self.requests.append(req)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def reply(*items, status="completed", model="gpt-6.2-sol"):
    return NS(output=list(items), status=status, model=model, incomplete_details=None,
              usage=NS(input_tokens=120, output_tokens=30, input_tokens_details=NS(cached_tokens=100)))


TOOL = ToolSpec("add", "Add numbers", {"type": "object", "properties": {"a": {"type": "number"}}})


async def test_tool_call_and_replay():
    reasoning = Item(type="reasoning", id="rs_1", encrypted_content="xyz", summary=[], status="completed")
    call = Item(type="function_call", id="fc_1", call_id="call_1", name="add", arguments='{"a": 2}',
                status="completed")
    fake = FakeResponses([reply(reasoning, call)])
    p = OpenAIProvider(client=NS(responses=fake))
    r = await p.chat([Message(role="user", content="add")], tools=[TOOL], system="sys")
    assert r.message.tool_calls == [ToolCall("call_1", "add", {"a": 2})]
    req = fake.requests[0]
    assert req["instructions"] == "sys" and req["store"] is False
    assert req["tools"][0]["strict"] is False and req["include"] == ["reasoning.encrypted_content"]
    assert r.usage.cache_read_tokens == 100
    # the provider's own turn is replayed unchanged (reasoning item kept, status dropped)
    items = to_openai([Message(role="user", content="add"), r.message,
                       Message(role="tool", content="2", tool_call_id="call_1", name="add")])
    assert items[1]["type"] == "reasoning" and items[1]["encrypted_content"] == "xyz"
    assert "status" not in items[1]
    assert items[-1] == {"type": "function_call_output", "call_id": "call_1", "output": "2"}


def test_other_providers_turns_are_rebuilt():
    m = Message(role="assistant", content="hi", tool_calls=[ToolCall("c1", "add", {"a": 1})],
                raw=[{"type": "text"}], raw_provider="anthropic")
    assert to_openai([m]) == [{"role": "assistant", "content": "hi"},
                              {"type": "function_call", "call_id": "c1", "name": "add", "arguments": '{"a": 1}'}]


async def test_no_credit_is_explained():
    err = type("RateLimitError", (Exception,), {})("Error code: 429 - insufficient_quota")
    err.status_code, err.code = 429, "insufficient_quota"
    p = OpenAIProvider(client=NS(responses=FakeResponses([err])))
    with pytest.raises(LLMError, match="no credits"):
        await p.chat([Message(role="user", content="x")])


def test_mode_and_pricing(monkeypatch):
    assert "openai" not in allowed_kinds("offline") and "openai" in allowed_kinds("hybrid")
    with pytest.raises(ModeError):
        create_provider({"type": "openai", "model": "gpt-6.2-sol"}, mode="offline")
    assert pricing_for("unknown-model").input == pricing_for("gpt-6.2-astra").input
