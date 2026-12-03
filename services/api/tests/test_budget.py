from conftest import FIXTURES, wait_state
from simkivo_api.studies import walltime_hours
from simkivo_scheduler import JobState

DONE = {"COMPLETED", "FAILED", "ERROR", "CANCELLED"}


def _trial(n, **kw):
    return {"kind": "manual", "cluster": "dev", "ntasks": 4,
            "spec": {"designs": [{"thickness": 1.5 + 0.1 * i} for i in range(n)]}, **kw}


def test_walltime_hours():
    assert walltime_hours("02:30:00") == 2.5 and walltime_hours("1-00:00:00") == 24


def test_defaults_and_overrides(make_client, monkeypatch):
    client, _ = make_client(None)
    with client:
        st = client.post("/api/studies", json={"name": "A", "product": "crashbox"}).json()
        b = st["budget"]
        assert (b["max_cost_usd"], b["max_runs"], b["custom"]) == (100.0, 1000, False)
        assert (b["runs"], b["spent_usd"], b["remaining_usd"]) == (0, 0.0, 100.0)

        st = client.patch(f"/api/studies/{st['id']}", json={"budget": {"max_cost_usd": 250}}).json()
        assert (st["budget"]["max_cost_usd"], st["budget"]["max_runs"], st["budget"]["custom"]) == (250, 1000, True)
        st = client.patch(f"/api/studies/{st['id']}", json={"budget": None}).json()
        assert st["budget"]["max_cost_usd"] == 100.0 and not st["budget"]["custom"]
        assert client.patch(f"/api/studies/{st['id']}", json={"budget": {"max_runs": 0}}).status_code == 422
        assert client.patch(f"/api/studies/{st['id']}", json={"budget": {"dollars": 5}}).status_code == 422

        monkeypatch.setenv("SIMKIVO_STUDY_BUDGET_USD", "40")
        monkeypatch.setenv("SIMKIVO_STUDY_MAX_RUNS", "7")
        b = client.get(f"/api/studies/{st['id']}").json()["budget"]
        assert (b["max_cost_usd"], b["max_runs"]) == (40.0, 7)
        made = client.post("/api/studies", json={"name": "B", "product": "crashbox",
                                                 "budget": {"max_runs": 3}}).json()
        assert (made["budget"]["max_cost_usd"], made["budget"]["max_runs"]) == (40.0, 3)


def test_run_limit_blocks_a_trial_and_a_retry(make_client):
    client, fake = make_client(FIXTURES / "crashbox", final=JobState.FAILED)
    with client:
        st = client.post("/api/studies", json={"name": "A", "product": "crashbox",
                                               "budget": {"max_runs": 3}}).json()
        prev = client.post(f"/api/studies/{st['id']}/trials/preview", json=_trial(4)).json()
        assert prev["estimate"]["ok"] is False and "limit of 3 runs" in prev["estimate"]["problems"][0]
        r = client.post(f"/api/studies/{st['id']}/trials", json=_trial(4))
        assert r.status_code == 422 and "Raise the study's budget" in r.json()["detail"]
        assert client.get(f"/api/studies/{st['id']}").json()["trials"] == [] and fake.submitted == []

        runs = client.post(f"/api/studies/{st['id']}/trials", json=_trial(3)).json()["runs"]
        for run in runs:
            wait_state(client, run["id"], DONE)
        r = client.post(f"/api/runs/{runs[0]['id']}/restart", json={"mode": "retry"})
        assert r.status_code == 422 and "limit of 3 runs" in r.json()["detail"]
        client.patch(f"/api/studies/{st['id']}", json={"budget": {"max_runs": 4}})
        r = client.post(f"/api/runs/{runs[0]['id']}/restart", json={"mode": "retry"})
        assert r.status_code == 201
        wait_state(client, r.json()["id"], DONE)


def test_cost_limit_uses_the_cluster_price(make_client):
    client, _ = make_client(None)
    with client:
        client.app.state.config.clusters["dev"].price_per_core_hour = 10.0
        st = client.post("/api/studies", json={"name": "A", "product": "crashbox"}).json()
        # no completed runs yet: the 2 h wall-clock limit x 4 ranks x $10 = $80 per run
        one = client.post(f"/api/studies/{st['id']}/trials/preview", json=_trial(1)).json()["estimate"]
        assert (one["ok"], one["cost_usd"], one["core_hours"]) == (True, 80.0, 8.0)
        assert "upper bound" in one["basis"]
        two = client.post(f"/api/studies/{st['id']}/trials/preview", json=_trial(2)).json()["estimate"]
        assert two["ok"] is False and "$160.00" in two["problems"][0]
        assert client.post(f"/api/studies/{st['id']}/trials", json=_trial(2)).status_code == 422
        client.patch(f"/api/studies/{st['id']}", json={"budget": {"max_cost_usd": 1000}})
        two = client.post(f"/api/studies/{st['id']}/trials/preview", json=_trial(2)).json()["estimate"]
        assert two["ok"] and two["budget"]["remaining_usd"] == 1000


def test_unpriced_clusters_only_count_runs(make_client):
    client, _ = make_client(None)
    with client:
        st = client.post("/api/studies", json={"name": "A", "product": "crashbox",
                                               "budget": {"max_cost_usd": 0}}).json()
        est = client.post(f"/api/studies/{st['id']}/trials/preview", json=_trial(5)).json()["estimate"]
        assert est["ok"] and est["cost_usd"] is None and est["priced"] is False
