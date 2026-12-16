from types import SimpleNamespace as NS

import pytest
from simkivo_llm import LLMError, Message, ModeError, allowed_kinds, create_provider
from simkivo_llm.sakana import SakanaProvider, pricing_for


class Item(NS):
    def model_dump(self, mode="json", exclude_none=True):
        return {k: v for k, v in vars(self).items() if v is not None}


class FakeResponses:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    async def create(self, **req):
        self.requests.append(req)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def reply(*items, orch=(0, 0, 0)):
    oi, oc, oo = orch
    usage = NS(input_tokens=1000, output_tokens=200,
               input_tokens_details=NS(cached_tokens=400, orchestration_input_tokens=oi,
                                       orchestration_input_cached_tokens=oc),
               output_tokens_details=NS(reasoning_tokens=0, orchestration_output_tokens=oo))
    return NS(output=list(items), status="completed", model="fugu-max-v2.0", incomplete_details=None,
              usage=usage)


async def test_request_and_orchestration_usage():
    call = Item(type="function_call", id="fc_1", call_id="call_1", name="add", arguments='{"a": 2}',
                status="completed")
    fake = FakeResponses([reply(call, orch=(300, 100, 50))])
    p = SakanaProvider(effort="xhigh", client=NS(responses=fake))
    r = await p.chat([Message(role="user", content="add")])
    req = fake.requests[0]
    assert req["model"] == "fugu-max-v2.0" and req["reasoning"] == {"effort": "xhigh"}
    assert req["store"] is False
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.cache_read_tokens) == (1300, 250, 500)
    assert r.message.raw_provider == "sakana"
    # (1300 - 500) * 1.0 + 500 * 0.1 + 250 * 4.5 per 1M
    assert p.pricing.cost(r.usage) == pytest.approx((800 * 1.0 + 500 * 0.1 + 250 * 4.5) / 1e6)


def test_effort_and_prices():
    with pytest.raises(ValueError):
        SakanaProvider(effort="medium", client=NS(responses=None))
    assert pricing_for("fugu-max-v2.0").output == 4.5
    assert pricing_for("unknown").output == 30.0  # dearest


async def test_errors_are_explained():
    class RateLimitError(Exception):
        status_code = 429

    no_credit = RateLimitError("Error code: 429 - Prepaid credit balance is exhausted. Add credits")
    p = SakanaProvider(client=NS(responses=FakeResponses([no_credit, RateLimitError("slow down")])))
    with pytest.raises(LLMError, match="no credits left"):
        await p.chat([Message(role="user", content="x")])
    with pytest.raises(LLMError, match="rate limited"):
        await p.chat([Message(role="user", content="x")])


def test_mode_and_registry(monkeypatch):
    assert "sakana" not in allowed_kinds("offline") and "sakana" in allowed_kinds("hybrid")
    with pytest.raises(ModeError):
        create_provider({"type": "sakana"}, mode="offline")
    p = create_provider({"type": "sakana", "client": NS(responses=None)}, mode="online")
    assert p.model == "fugu-max-v2.0" and p.effort == "high"
    monkeypatch.delenv("SAKANA_API_KEY", raising=False)
    with pytest.raises(LLMError, match="SAKANA_API_KEY"):
        create_provider({"type": "sakana"}, mode="online")
