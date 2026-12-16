import subprocess
import sys
from types import SimpleNamespace as NS

import pytest
from simkivo_llm import (
    LLMError,
    Message,
    ModeError,
    ToolCall,
    ToolSpec,
    Usage,
    allowed_kinds,
    create_provider,
)
from simkivo_llm.claude import AnthropicProvider, pricing_for, to_anthropic


class FakeMessages:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    async def create(self, **req):
        self.requests.append(req)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def fake_client(*responses):
    return NS(beta=NS(messages=FakeMessages(responses)))


class Block(NS):
    def model_dump(self, mode="json", exclude_none=True):
        return {k: v for k, v in vars(self).items() if v is not None}


def reply(*blocks, stop="end_turn", usage=None, model="claude-opus-5-5"):
    u = usage or NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
                    cache_creation_input_tokens=0)
    return NS(content=list(blocks), stop_reason=stop, usage=u, model=model, stop_details=None)


SPEC = ToolSpec("get_run", "Read a run", {"type": "object", "properties": {"run_id": {"type": "string"}}})


def test_modes_keep_online_and_offline_apart(monkeypatch):
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "offline")
    assert allowed_kinds() == ["ollama", "openai_compat"]
    with pytest.raises(ModeError):
        create_provider({"type": "anthropic"})
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "online")
    assert allowed_kinds() == ["anthropic", "openai", "sakana"]
    with pytest.raises(ModeError):
        create_provider({"type": "ollama", "model": "x"})
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "hybrid")
    p = create_provider({"type": "anthropic", "client": fake_client()})
    assert p.online and p.model == "claude-opus-5-5"
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "cloud")
    with pytest.raises(ValueError):
        allowed_kinds()


def test_offline_never_imports_the_claude_sdk():
    code = ("import sys, simkivo_llm\n"
            "p = simkivo_llm.create_provider({'type': 'ollama', 'model': 'x'})\n"
            "try:\n    simkivo_llm.create_provider({'type': 'anthropic'})\n"
            "except simkivo_llm.ModeError:\n    pass\n"
            "assert 'anthropic' not in sys.modules and 'simkivo_llm.claude' not in sys.modules\n")
    env = {"SIMKIVO_LLM_MODE": "offline", "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, "-c", code], check=True, env=env)


def test_history_conversion_groups_tool_results_and_replays_raw_blocks():
    raw = [{"type": "thinking", "thinking": "", "signature": "sig"},
           {"type": "tool_use", "id": "t1", "name": "get_run", "input": {"run_id": "a"}},
           {"type": "tool_use", "id": "t2", "name": "get_run", "input": {"run_id": "b"}}]
    msgs = [
        Message("user", "compare a and b"),
        Message("assistant", "", [ToolCall("t1", "get_run", {"run_id": "a"}),
                                  ToolCall("t2", "get_run", {"run_id": "b"})],
                raw=raw, raw_provider="anthropic"),
        Message("tool", '{"id": "a"}', tool_call_id="t1", name="get_run"),
        Message("tool", "error: run 'b' not found", tool_call_id="t2", name="get_run"),
        # a turn another provider wrote: rebuilt from text and tool calls
        Message("assistant", "ok", [ToolCall("t3", "get_run", {"run_id": "c"})],
                raw={"x": 1}, raw_provider="ollama"),
    ]
    out = to_anthropic(msgs)
    assert out[1] == {"role": "assistant", "content": raw}  # unchanged, thinking signature kept
    assert out[2]["role"] == "user" and [b["tool_use_id"] for b in out[2]["content"]] == ["t1", "t2"]
    assert out[2]["content"][1]["is_error"] is True and "is_error" not in out[2]["content"][0]
    assert out[3]["content"] == [{"type": "text", "text": "ok"},
                                 {"type": "tool_use", "id": "t3", "name": "get_run",
                                  "input": {"run_id": "c"}}]


async def test_chat_request_response_usage_and_cost():
    usage = NS(input_tokens=1000, output_tokens=500, cache_read_input_tokens=8000,
               cache_creation_input_tokens=2000)
    client = fake_client(reply(Block(type="thinking", thinking="", signature="s"),
                               Block(type="text", text="checking"),
                               Block(type="tool_use", id="t1", name="get_run", input={"run_id": "a"}),
                               stop="tool_use", usage=usage))
    p = AnthropicProvider(client=client)
    r = await p.chat([Message("user", "hi")], tools=[SPEC], system="be brief")
    req = client.beta.messages.requests[0]
    assert req["model"] == "claude-opus-5-5" and req["system"] == "be brief"
    assert req["tools"][0]["input_schema"]["properties"]["run_id"] == {"type": "string"}
    assert req["output_config"] == {"effort": "medium"} and req["cache_control"] == {"type": "ephemeral"}
    assert req["fallbacks"] == "default" and req["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in req  # Opus 5.5 always thinks; effort is the control
    assert r.message.content == "checking" and r.message.tool_calls[0].arguments == {"run_id": "a"}
    assert r.message.raw_provider == "anthropic" and r.message.raw[0]["signature"] == "s"
    assert r.usage == Usage(11000, 500, 8000, 2000)
    # $4 in / $20 out / $0.20 cache read / $5 cache write per MTok
    assert p.pricing.cost(r.usage) == pytest.approx((1000 * 4 + 8000 * 0.2 + 2000 * 5 + 500 * 20) / 1e6)
    assert pricing_for("claude-haiku-5-5").input == 0.10


async def test_haiku_has_no_server_side_fallback():
    client = fake_client(reply(Block(type="text", text="hi"), model="claude-haiku-5-5"))
    await AnthropicProvider("claude-haiku-5-5", client=client).chat([Message("user", "hi")])
    assert "fallbacks" not in client.beta.messages.requests[0]


async def test_refusal_and_errors_are_readable():
    refused = reply(Block(type="text", text=""), stop="refusal")
    refused.stop_details = NS(category="cyber")
    p = AnthropicProvider(client=fake_client(refused))
    r = await p.chat([Message("user", "x")])
    assert "declined" in r.message.content and "[cyber]" in r.message.content and not r.message.tool_calls

    class AuthenticationError(Exception):
        status_code = 401

    p = AnthropicProvider(client=fake_client(AuthenticationError("bad key")))
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        await p.chat([Message("user", "x")])
