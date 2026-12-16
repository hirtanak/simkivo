from types import SimpleNamespace as NS

from simkivo_llm.claude import AnthropicProvider
from test_chat import ScriptedLLM, say, wait_chat


class Block(NS):
    def model_dump(self, mode="json", exclude_none=True):
        return {k: v for k, v in vars(self).items() if v is not None}


class FakeMessages:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    async def create(self, **req):
        self.requests.append(req)
        return self.responses.pop(0)


def reply(*blocks, stop="end_turn"):
    return NS(content=list(blocks), stop_reason=stop, model="claude-opus-5-5", stop_details=None,
              usage=NS(input_tokens=1200, output_tokens=80, cache_read_input_tokens=0,
                       cache_creation_input_tokens=0))


def test_offline_lists_and_creates_local_chats_only(make_client, monkeypatch):
    monkeypatch.delenv("SIMKIVO_LLM_MODE", raising=False)
    client, _ = make_client(None, llm=lambda *a: ScriptedLLM([say("hi")]))
    with client:
        cfg = client.get("/api/chat/config").json()
        assert cfg["mode"] == "offline" and cfg["default_provider"] == "ollama"
        assert [p["name"] for p in cfg["providers"]] == ["ollama"]
        r = client.post("/api/chats", json={"provider": "anthropic"})
        assert r.status_code == 422 and "offline" in r.json()["detail"]
        assert client.post("/api/chats").json()["provider"] == "ollama"


def test_a_claude_chat_cannot_run_after_switching_to_offline(make_client, monkeypatch):
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "hybrid")
    client, _ = make_client(None, llm=lambda *a: ScriptedLLM([say("hi")]))
    with client:
        names = [p["name"] for p in client.get("/api/chat/config").json()["providers"]]
        assert names == ["ollama", "anthropic", "openai", "sakana"]
        chat = client.post("/api/chats", json={"provider": "anthropic"}).json()
        assert (chat["provider"], chat["model"]) == ("anthropic", "claude-opus-5-5")
        monkeypatch.setenv("SIMKIVO_LLM_MODE", "offline")
        r = client.post(f"/api/chats/{chat['id']}/messages", json={"text": "hello"})
        assert r.status_code == 409 and "offline" in r.json()["detail"]


def test_online_chat_runs_tools_through_claude_and_replays_thinking(make_client, monkeypatch):
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "online")
    fake = FakeMessages([
        reply(Block(type="thinking", thinking="", signature="sig-1"),
              Block(type="tool_use", id="tu1", name="get_product", input={"product": "crashbox"}),
              stop="tool_use"),
        reply(Block(type="text", text="板厚は mm 単位です。")),
    ])
    made = []

    def factory(kind, model):
        assert kind == "anthropic"  # online mode never builds a local provider
        made.append(model)
        return AnthropicProvider(model, client=NS(beta=NS(messages=fake)))

    client, _ = make_client(None, llm=factory)
    with client:
        cfg = client.get("/api/chat/config").json()
        assert [p["name"] for p in cfg["providers"]] == ["anthropic", "openai", "sakana"] and cfg["providers"][0]["online"]
        chat = client.post("/api/chats").json()
        assert chat["provider"] == "anthropic"
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "クラッシュボックスの単位は？"})
        c = wait_chat(client, chat["id"], {"idle", "error"})
        assert c["status"] == "idle", c
        assert c["messages"][-1]["content"] == "板厚は mm 単位です。"
        second = fake.requests[1]["messages"]
        # the assistant turn goes back unchanged (thinking signature), then the tool result
        assert second[1] == {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "", "signature": "sig-1"},
            {"type": "tool_use", "id": "tu1", "name": "get_product", "input": {"product": "crashbox"}}]}
        assert second[2]["content"][0]["tool_use_id"] == "tu1"
        assert '"thickness"' in second[2]["content"][0]["content"]
        # 2 requests x (1200 in x $4 + 80 out x $20) per MTok
        assert c["usage"]["cost_usd"] == round(2 * (1200 * 4 + 80 * 20) / 1e6, 6)
        assert made == ["claude-opus-5-5"]


def test_model_name_may_carry_the_effort(monkeypatch):
    from simkivo_api.chat import default_provider, split_effort

    monkeypatch.delenv("SIMKIVO_SAKANA_EFFORT", raising=False)
    monkeypatch.setenv("SIMKIVO_LLM_MODE", "hybrid")
    monkeypatch.setenv("SAKANA_API_KEY", "fish_test")
    assert split_effort("sakana", "fugu-max-v2.0@xhigh") == ("fugu-max-v2.0", "xhigh")
    assert split_effort("sakana", "fugu-max-v2.0") == ("fugu-max-v2.0", "high")
    assert split_effort("ollama", "qwen4-ja:35b@x") == ("qwen4-ja:35b@x", None)
    p = default_provider("sakana", "fugu-max-v2.0@xhigh")
    assert (p.name, p.model, p.effort) == ("sakana", "fugu-max-v2.0", "xhigh")
