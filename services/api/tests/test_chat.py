import time

from conftest import FIXTURES, wait_state
from simkivo_llm import ChatResponse, LLMProvider, Message, ToolCall, Usage


class ScriptedLLM(LLMProvider):
    """Replays tool calls; each step may look at the conversation so far."""

    name = "scripted"

    def __init__(self, steps):
        super().__init__("scripted-model")
        self.steps = list(steps)
        self.seen: list[list[Message]] = []

    async def chat(self, messages, tools=None, system=None, **options):
        self.seen.append(list(messages))
        step = self.steps.pop(0)
        msg = step(messages) if callable(step) else step
        return ChatResponse(message=msg, model=self.model, usage=Usage(100, 20))

    async def stream(self, *a, **k):  # pragma: no cover - not used by the chat service
        raise NotImplementedError


def call(name, **args):
    return Message(role="assistant", content="", tool_calls=[ToolCall(f"c-{name}", name, args)])


def say(text):
    return Message(role="assistant", content=text)


def wait_chat(client, chat_id, statuses, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        c = client.get(f"/api/chats/{chat_id}").json()
        if c["status"] in statuses:
            return c
        time.sleep(0.1)
    raise AssertionError(f"chat stuck in {c['status']}")


def last_tool(chat, name):
    return next(m for m in reversed(chat["messages"]) if m["role"] == "tool" and m["name"] == name)


def test_submit_needs_approval_then_runs(make_client):
    def submit_from_check(messages):
        # the model uses the run id it got from the first tool result
        return call("submit_run", product="crashbox", cluster="dev", label="t2.0 via chat",
                    params={"thickness": 2.0}, base_run_id=base_id[0])

    def wait_for_new(messages):
        import json
        new_id = json.loads(messages[-1].content)["run_id"]
        return call("wait_for_runs", run_ids=[new_id], timeout_s=30)

    llm = ScriptedLLM([
        call("check_design", product="crashbox", params={"thickness": 2.0}),
        submit_from_check,
        wait_for_new,
        say("done: absorbed energy reported"),
    ])
    client, fake = make_client(FIXTURES / "crashbox", llm=lambda *a: llm)
    base_id = []
    with client:
        base = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "label": "base"}).json()
        wait_state(client, base["id"], {"COMPLETED"})
        base_id.append(base["id"])

        chat = client.post("/api/chats").json()
        assert client.post(f"/api/chats/{chat['id']}/messages", json={"text": "板厚を2.0に"}).status_code == 202
        c = wait_chat(client, chat["id"], {"waiting_approval", "error"})
        assert c["status"] == "waiting_approval"
        prev = c["pending"]["preview"]
        assert prev["changed_params"] == {"thickness": 2.0} and prev["base_run"] == "base"
        assert len(fake.submitted) == 1  # nothing submitted before approval
        check = last_tool(c, "check_design")["content"]
        assert '"valid": true' in check and "estimated_mean_crush_force_kN" in check

        # a second message while waiting is refused
        assert client.post(f"/api/chats/{chat['id']}/messages", json={"text": "x"}).status_code == 409

        assert client.post(f"/api/chats/{chat['id']}/decision", json={"approved": True}).status_code == 202
        c = wait_chat(client, chat["id"], {"idle", "error"})
        assert c["status"] == "idle", c
        assert len(fake.submitted) == 2
        waited = last_tool(c, "wait_for_runs")["content"]
        assert '"all_finished": true' in waited and "absorbed_energy_J" in waited
        assert c["messages"][-1]["content"] == "done: absorbed energy reported"
        assert c["title"] == "板厚を2.0に" and c["usage"]["input_tokens"] == 400

        runs = client.get("/api/runs").json()
        new = next(r for r in runs if r["label"] == "t2.0 via chat")
        assert new["params"]["thickness"] == 2.0 and new["params"]["length"] == 200


def test_rejection_is_reported_to_the_model(make_client):
    llm = ScriptedLLM([
        call("submit_run", product="crashbox", cluster="dev", label="x", params={"thickness": 3.0}),
        lambda msgs: say("ok, not submitted" if "rejected" in msgs[-1].content else "??"),
    ])
    client, fake = make_client(FIXTURES / "crashbox", llm=lambda *a: llm)
    with client:
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "go"})
        wait_chat(client, chat["id"], {"waiting_approval"})
        client.post(f"/api/chats/{chat['id']}/decision", json={"approved": False, "note": "too thick"})
        c = wait_chat(client, chat["id"], {"idle", "error"})
        assert c["messages"][-1]["content"] == "ok, not submitted"
        assert "too thick" in last_tool(c, "submit_run")["content"]
        assert fake.submitted == []


def test_invalid_parameters_come_back_as_tool_errors(make_client):
    llm = ScriptedLLM([
        call("check_design", product="crashbox", params={"beads": [{"z": 50, "depth": 30}]}),
        call("get_product", product="nonexistent"),
        say("fixed"),
    ])
    client, _ = make_client(None, llm=lambda *a: llm)
    with client:
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "deep bead"})
        c = wait_chat(client, chat["id"], {"idle", "error"})
        assert "too deep" in last_tool(c, "check_design")["content"]
        assert "invalid arguments" in last_tool(c, "get_product")["content"]  # enum enforced
        assert c["status"] == "idle"


def test_submit_study_one_approval_for_all_designs(make_client):
    llm = ScriptedLLM([
        call("submit_study", product="crashbox", cluster="dev", label_prefix="Thick study",
             doe={"n": 3, "ranges": {"thickness": [1.4, 2.2]}, "seed": 3}, include_baseline=True),
        call("wait_for_runs", run_ids=[], timeout_s=30),  # replaced below
        say("done"),
    ])

    def wait_all(messages):
        import json
        ids = [r["run_id"] for r in json.loads(messages[-1].content)["runs"]]
        return call("wait_for_runs", run_ids=ids, timeout_s=60)

    llm.steps[1] = wait_all
    llm.steps.insert(2, call("rank_runs", product="crashbox", label_prefix="Thick study",
                             sort_by="peak_force_kN", second_objective="absorbed_energy_J"))
    client, fake = make_client(FIXTURES / "crashbox", llm=lambda *a: llm)
    with client:
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "板厚を振って3案"})
        c = wait_chat(client, chat["id"], {"waiting_approval", "error"})
        prev = c["pending"]["preview"]
        assert prev["action"] == "Submit study" and prev["count"] == 4 and len(prev["designs"]) == 3
        assert all(1.4 <= d["thickness"] <= 2.2 for d in prev["designs"])
        assert fake.submitted == []
        client.post(f"/api/chats/{chat['id']}/decision", json={"approved": True})
        c = wait_chat(client, chat["id"], {"idle", "error"}, timeout=120)
        assert c["status"] == "idle", c
        runs = client.get("/api/runs").json()
        for r in runs:
            wait_state(client, r["id"], {"COMPLETED", "FAILED", "ERROR"})
        # baseline + 3 designs, one approval, one job array
        assert [s.array_size for s, _ in fake.submitted] == [4]
        labels = sorted(r["label"] for r in runs)
        assert labels[0] == "Thick study T1 D01 thickness=" + labels[0].split("=")[1]
        assert "Thick study T1 baseline" in labels
        # the study and its first trial were created, and every run is linked to them
        studies = client.get("/api/studies").json()
        assert [s["name"] for s in studies] == ["Thick study"] and studies[0]["runs"] == 4
        assert {(r["study_id"], r["trial_id"]) for r in runs} == {
            (studies[0]["id"], client.get(f"/api/studies/{studies[0]['id']}").json()["trials"][0]["id"])}
        ranked = last_tool(c, "rank_runs")["content"]
        assert '"pareto_optimal"' in ranked and "/study?product=crashbox&prefix=Thick%20study" in ranked


def test_submit_study_rejects_non_numeric_ranges(make_client):
    llm = ScriptedLLM([
        call("submit_study", product="crashbox", cluster="dev", label_prefix="x",
             doe={"n": 2, "ranges": {"beads": [0, 1]}}),
        say("ok"),
    ])
    client, fake = make_client(None, llm=lambda *a: llm)
    with client:
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "go"})
        c = wait_chat(client, chat["id"], {"waiting_approval", "idle", "error"})
        # invalid requests are not put to the user: the model gets the error to fix
        assert c["status"] == "idle" and c["pending"] is None
        assert "not numeric" in last_tool(c, "submit_study")["content"]
        assert fake.submitted == []


def test_study_chat_adds_trials_to_its_study(make_client):
    seen_systems = []
    llm = ScriptedLLM([
        call("create_trial", kind="doe", cluster="dev",
             spec={"n": 2, "ranges": {"thickness": [1.5, 2.0]}}, note="asked in chat"),
        call("rank_runs"),  # study and objectives come from the chat's study
        say("done"),
    ])
    orig = llm.chat

    async def spy(messages, tools=None, system=None):
        seen_systems.append(system)
        return await orig(messages, tools=tools, system=system)

    llm.chat = spy
    client, fake = make_client(FIXTURES / "crashbox", llm=lambda *a: llm)
    with client:
        st = client.post("/api/studies", json={"name": "Box", "product": "crashbox"}).json()
        chat = client.post(f"/api/studies/{st['id']}/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "2案追加して"})
        c = wait_chat(client, chat["id"], {"waiting_approval", "error"})
        prev = c["pending"]["preview"]
        assert prev["action"] == "Add trial" and prev["study"] == "Box" and prev["count"] == 2
        client.post(f"/api/chats/{chat['id']}/decision", json={"approved": True})
        c = wait_chat(client, chat["id"], {"idle", "error"}, timeout=120)
        assert c["status"] == "idle", c
        runs = client.get(f"/api/runs?study_id={st['id']}").json()
        assert len(runs) == 2
        for r in runs:
            wait_state(client, r["id"], {"COMPLETED", "FAILED", "ERROR"})
        assert [s.array_size for s, _ in fake.submitted] == [2]  # the trial's 2 designs, one array
        trial = client.get(f"/api/studies/{st['id']}").json()["trials"][0]
        assert trial["chat_session_id"] == chat["id"] and trial["note"] == "asked in chat"
        assert f'study_id {st["id"]}' in seen_systems[0]
        ranked = last_tool(c, "rank_runs")["content"]
        assert '"sort_by": "absorbed_energy_J"' in ranked and f"/studies?id={st['id']}" in ranked


def test_empty_answer_is_retried_not_ended(make_client):
    llm = ScriptedLLM([say(""), say("ここまでの結果です")])
    client, _ = make_client(None, llm=lambda *a: llm)
    with client:
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "要約して"})
        c = wait_chat(client, chat["id"], {"idle", "error"})
        answers = [m["content"] for m in c["messages"] if m["role"] == "assistant"]
        assert answers == ["ここまでの結果です"]  # the empty reply is not kept
        assert "empty" in llm.seen[1][-1].content  # the retry asked the model to continue


def test_extension_adds_tools_and_system_text(make_client):
    """ChatService.extend (used by the LLM bench) adds tools and system-prompt text per chat."""
    from simkivo_api.chat import ChatTool
    from simkivo_llm import ToolSpec

    seen = {}

    def step(msgs):
        return call("note", text="hi")

    llm = ScriptedLLM([step, lambda msgs: say("done " + msgs[-1].content)])
    orig = llm.chat

    async def chat(messages, tools=None, system=None, **options):
        seen["tools"], seen["system"] = [t.name for t in tools], system
        return await orig(messages, tools, system, **options)

    llm.chat = chat
    client, _ = make_client(None, llm=lambda *a: llm)
    with client:
        async def note(text):
            return {"noted": text}

        client.app.state.chats.extend = lambda chat, toolbox: (
            [ChatTool(ToolSpec("note", "Take a note", {"type": "object", "properties": {"text": {"type": "string"}}}),
                      note)], "\n- EXTRA RULE\n")
        chat_ = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat_['id']}/messages", json={"text": "go"})
        c = wait_chat(client, chat_["id"], {"idle", "error"})
        assert "note" in seen["tools"] and "get_product" in seen["tools"]
        assert seen["system"].endswith("\n- EXTRA RULE\n")
        assert c["messages"][-1]["content"] == 'done {"noted": "hi"}'


def test_too_many_ranks_come_back_without_an_approval_card(make_client):
    llm = ScriptedLLM([
        call("submit_run", product="crashbox", cluster="dev", label="big", ntasks=16,
             params={"thickness": 1.8}),
        say("fewer ranks then"),
    ])
    client, fake = make_client(None, llm=lambda *a: llm)
    with client:
        cfg = client.app.state.config.clusters["dev"]
        cfg.max_tasks_per_node, cfg.max_nodes = 4, 1
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "run it on 16 cores"})
        c = wait_chat(client, chat["id"], {"idle", "error", "waiting_approval"})
        assert c["status"] == "idle"
        assert "use at most 4 ranks" in last_tool(c, "submit_run")["content"]
        assert not fake.submitted


def test_run_files_can_be_listed_read_and_looked_at(make_client):
    import asyncio

    from conftest import USER
    from simkivo_api.chat import Toolbox, _to_message

    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
    llm = ScriptedLLM([
        call("view_run_image", run_id="RUN", path="plots/mesh.png"),
        lambda msgs: say(f"pictures {len(msgs[-1].images)} {msgs[-1].images[0].media_type}"
                         if msgs[-1].images else "no picture"),
    ])
    client, _ = make_client(FIXTURES / "crashbox", llm=lambda *a: llm)
    with client:
        run = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "label": "r"}).json()
        wait_state(client, run["id"], {"COMPLETED"})
        runner = client.app.state.runner
        res = runner.run_dir(run["id"]) / "results"
        (res / "plots").mkdir(parents=True, exist_ok=True)
        (res / "log.flow").write_text("\n".join(f"| {i}| -{i / 1000:.3f}| 0.82| 0.0207|" for i in range(1000)))
        (res / "plots" / "mesh.png").write_bytes(png)
        (res / "blob.bin").write_bytes(b"\0\1\2" * 100)
        tb = Toolbox(runner, USER)

        files = asyncio.run(tb.list_run_files(run["id"]))["files"]
        assert {"path": "log.flow", "bytes": (res / "log.flow").stat().st_size} in files
        out = asyncio.run(tb.read_run_file(run["id"], "log.flow"))
        assert out["total_lines"] == 1000 and len(out["lines"]) == 80 and out["lines"][-1].startswith("1000: | 999|")
        out = asyncio.run(tb.read_run_file(run["id"], "log.flow", grep=r"\| 5\d\d\|", tail=3))
        assert out["matches"] == 100 and [ln.split(":")[0] for ln in out["lines"]] == ["598", "599", "600"]
        out = asyncio.run(tb.read_run_file(run["id"], "log.flow", start=10, count=2))
        assert out["lines"] == ["10: | 9| -0.009| 0.82| 0.0207|", "11: | 10| -0.010| 0.82| 0.0207|"]
        for bad in ("../../simkivo.db", "/etc/hosts", "nope.txt"):
            try:
                asyncio.run(tb.read_run_file(run["id"], bad))
                raise AssertionError(f"{bad} was read")
            except ValueError as e:
                assert "not a result file" in str(e)
        try:
            asyncio.run(tb.read_run_file(run["id"], "blob.bin"))
            raise AssertionError("binary read")
        except ValueError as e:
            assert "not a text file" in str(e)

        # a picture: the chat keeps a reference, the model receives the bytes
        global_steps = llm.steps
        global_steps[0].tool_calls[0].arguments["run_id"] = run["id"]
        chat = client.post("/api/chats").json()
        client.post(f"/api/chats/{chat['id']}/messages", json={"text": "show me the mesh"})
        c = wait_chat(client, chat["id"], {"idle", "error"})
        tool_msg = last_tool(c, "view_run_image")
        assert tool_msg["images"] == [{"run_id": run["id"], "path": "plots/mesh.png", "media_type": "image/png"}]
        assert "_images" not in tool_msg["content"]
        assert c["messages"][-1]["content"] == "pictures 1 image/png"
        assert _to_message(tool_msg, client.app.state.chats._image).images[0].data == png
        assert _to_message(tool_msg).images == []  # without a loader nothing is read


def test_the_diagnosis_hint_is_in_product_chats_and_can_be_turned_off(make_client):
    from simkivo_api.chat import DIAGNOSIS_HINT, system_prompt

    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        runner = client.app.state.runner
        assert DIAGNOSIS_HINT in system_prompt(runner)
        assert DIAGNOSIS_HINT not in system_prompt(runner, hint=False)
        assert client.app.state.chats.diagnosis_hint is True
