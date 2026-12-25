"""Simkivo's core limit per cluster (QUEUED runs, job arrays) and choosing a cluster for "auto"."""

import asyncio
import threading
import time

import pytest
from conftest import FIXTURES, wait_state
from simkivo_api.cluster_monitor import ClusterState
from simkivo_api.db import Database, Run
from simkivo_api.events import Broker
from simkivo_api.placement import ranks_in_use
from simkivo_api.runner import Runner
from simkivo_scheduler.config import Config
from simkivo_scheduler.models import JobState, JobStatus

DONE = {"COMPLETED", "FAILED", "ERROR"}


def _hold(fake):
    """Jobs run until the gate opens."""
    gate = threading.Event()

    async def wait(job_id, poll=5.0, timeout=None, on_change=None, **_):
        on_change(JobStatus(job_id=job_id, state=JobState.RUNNING))
        while not gate.is_set():
            await asyncio.sleep(0.05)
        return JobStatus(job_id=job_id, state=JobState.COMPLETED, raw_state="COMPLETED")

    fake.wait = wait
    return gate


def _until(client, run_id, state, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/runs/{run_id}").json()
        if r["state"] == state:
            return r
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} is {r['state']}, not {state}")


def test_runs_over_the_limit_wait_in_simkivo(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    gate = _hold(fake)
    with client:
        client.app.state.config.clusters["dev"].max_simkivo_cores = 4
        body = {"product": "crashbox", "cluster": "dev", "ntasks": 4}
        first = client.post("/api/runs", json=body | {"label": "a"}).json()["id"]
        _until(client, first, "RUNNING")
        second = client.post("/api/runs", json=body | {"label": "b", "params": {"thickness": 2.0}}).json()["id"]
        queued = _until(client, second, "QUEUED")
        assert "4 of 4 cores in use" in queued["notice"] and len(fake.submitted) == 1
        gate.set()
        assert wait_state(client, first, DONE)["state"] == "COMPLETED"
        done = wait_state(client, second, DONE)
        assert done["state"] == "COMPLETED" and len(fake.submitted) == 2 and not done["notice"]


def test_a_queued_run_can_be_cancelled(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    gate = _hold(fake)
    with client:
        client.app.state.config.clusters["dev"].max_simkivo_cores = 4
        body = {"product": "crashbox", "cluster": "dev", "ntasks": 4}
        first = client.post("/api/runs", json=body).json()["id"]
        _until(client, first, "RUNNING")
        second = client.post("/api/runs", json=body | {"params": {"thickness": 2.0}}).json()["id"]
        _until(client, second, "QUEUED")
        assert client.post(f"/api/runs/{second}/cancel").json()["state"] == "CANCELLED"
        gate.set()
        wait_state(client, first, DONE)
        time.sleep(0.5)
        assert len(fake.submitted) == 1  # the cancelled one never went to the cluster


def test_more_ranks_than_the_limit_are_refused(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    with client:
        client.app.state.config.clusters["dev"].max_simkivo_cores = 4
        rid = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "ntasks": 8}).json()["id"]
        r = wait_state(client, rid, DONE)
        assert r["state"] == "ERROR" and "limit" in r["error"] and not fake.submitted


def test_a_job_array_runs_as_many_elements_as_fit(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    gate = _hold(fake)
    with client:
        client.app.state.config.clusters["dev"].max_simkivo_cores = 8
        st = client.post("/api/studies", json={"name": "S", "product": "crashbox"}).json()
        trial = client.post(f"/api/studies/{st['id']}/trials", json={
            "kind": "manual", "cluster": "dev", "ntasks": 4,
            "spec": {"designs": [{"thickness": t} for t in (1.6, 1.8, 2.0)]}}).json()
        ids = [r["id"] for r in trial["runs"]]
        for rid in ids:
            _until(client, rid, "RUNNING")
        spec, _ = fake.submitted[0]
        assert spec.array_size == 3 and spec.array_max_parallel == 2
        db = client.app.state.runner.db
        assert ranks_in_use(db, "dev") == 8  # 3 elements, 2 at a time, 4 ranks each
        gate.set()
        for rid in ids:
            assert wait_state(client, rid, DONE)["state"] == "COMPLETED"


# --- placement -----------------------------------------------------------------------------

class _Monitor:
    def __init__(self, states):
        self.states = states

    def state(self, name):
        return self.states.get(name) or ClusterState(name)


def _runner(tmp_path, **extra):
    clusters = {n: {"scheduler": "slurm", "transport": {"type": "local"}, "max_tasks_per_node": 8,
                    **extra.get(n, {})} for n in ("a", "b")}
    runner = Runner(Database(f"sqlite:///{tmp_path / 'p.db'}"), Config.model_validate({"clusters": clusters}),
                    tmp_path, Broker(), cluster_factory=lambda name: None)
    return runner


def _st(name, free, status="ok", solvers=None):
    return ClusterState(name, checked_at="t", status=status, free_ranks=free, solvers=solvers)


def _completed(runner, cluster, wall):
    runner.db.add(Run(owner_id="u", product="airfoil_flow", cluster=cluster, ntasks=8, state="COMPLETED",
                      kpis={"_usage": {"wall_s": wall}}))


def test_auto_prefers_a_cluster_that_can_start_now(tmp_path):
    runner = _runner(tmp_path)
    runner.placer.monitor = _Monitor({"a": _st("a", [0, 0]), "b": _st("b", [8])})
    name, placement = runner.placer.choose("u", "airfoil_flow", 8, "auto")
    assert name == "b" and placement["candidates"]["b"]["fits_now"] and not placement["candidates"]["a"]["fits_now"]


def test_auto_weighs_the_run_time(tmp_path):
    runner = _runner(tmp_path)
    runner.placer.monitor = _Monitor({"a": _st("a", [8]), "b": _st("b", [8])})
    _completed(runner, "a", 1200)
    _completed(runner, "b", 300)
    assert runner.placer.choose("u", "airfoil_flow", 8, "auto")[0] == "b"
    # b busy: waiting one run (300 s) and running it (300 s) still beats 1200 s on a
    runner.placer.monitor = _Monitor({"a": _st("a", [8]), "b": _st("b", [0])})
    assert runner.placer.choose("u", "airfoil_flow", 8, "auto")[0] == "b"


def test_auto_leaves_out_clusters_that_cannot_run_it(tmp_path):
    runner = _runner(tmp_path, b={"max_simkivo_cores": 4})
    runner.placer.monitor = _Monitor({"a": _st("a", [8], solvers=["calculix-2.24"]), "b": _st("b", [8])})
    with pytest.raises(ValueError, match="su2 not installed"):
        runner.placer.choose("u", "airfoil_flow", 8, "auto")
    runner.placer.monitor = _Monitor({"a": _st("a", [8], status="unreachable"), "b": _st("b", [8])})
    name, placement = runner.placer.choose("u", "airfoil_flow", 4, "auto")
    assert name == "b" and placement["excluded"]["a"] == "cluster unreachable"
    # only the named ones
    runner.placer.monitor = _Monitor({"a": _st("a", [8]), "b": _st("b", [8])})
    assert runner.placer.choose("u", "airfoil_flow", 4, "auto:a")[0] == "a"
    with pytest.raises(ValueError, match="limit 4"):
        runner.placer.choose("u", "airfoil_flow", 8, "auto:b")


def test_create_with_auto_records_the_placement(make_client):
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        rid = client.post("/api/runs", json={"product": "crashbox", "cluster": "auto"}).json()["id"]
        r = wait_state(client, rid, DONE)
        assert r["cluster"] == "dev" and r["placement"]["requested"] == "auto" and r["placement"]["chosen"] == "dev"


# --- moving runs that wait -----------------------------------------------------------------

def test_a_waiting_auto_run_moves_once(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    gate = threading.Event()
    statuses = {}

    async def wait(job_id, poll=5.0, timeout=None, on_change=None, **_):
        on_change(JobStatus(job_id=job_id, state=JobState.PENDING))
        while not gate.is_set():
            await asyncio.sleep(0.05)
        return JobStatus(job_id=job_id, state=JobState.COMPLETED, raw_state="COMPLETED")

    async def status(job_id):
        return JobStatus(job_id=job_id, state=statuses.get(job_id, JobState.PENDING))

    fake.wait, fake.status = wait, status
    with client:
        runner = client.app.state.runner
        cfg = client.app.state.config
        cfg.clusters["dev2"] = cfg.clusters["dev"].model_copy()
        runner.placer.monitor = _Monitor({"dev": _st("dev", [8]), "dev2": _st("dev2", [0])})
        rid = client.post("/api/runs", json={"product": "crashbox", "cluster": "auto"}).json()["id"]
        r = _until(client, rid, "PENDING")
        assert r["cluster"] == "dev"
        runner.move_after_s = 0.01
        time.sleep(0.05)
        # dev is full now, dev2 has room
        runner.placer.monitor = _Monitor({"dev": _st("dev", [0]), "dev2": _st("dev2", [8])})
        moved = client.portal.call(runner.move_waiting)
        assert moved == [{"run_id": rid, "from": "dev", "to": "dev2"}]
        assert fake.cancelled == ["42"]
        r = _until(client, rid, "PENDING")
        assert r["cluster"] == "dev2" and r["placement"]["moved"]["from"] == "dev" and len(fake.submitted) == 2
        # once only
        runner.placer.monitor = _Monitor({"dev": _st("dev", [8]), "dev2": _st("dev2", [0])})
        assert client.portal.call(runner.move_waiting) == []
        gate.set()
        assert wait_state(client, rid, DONE)["state"] == "COMPLETED"


def test_a_started_or_named_run_does_not_move(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    gate = threading.Event()

    async def wait(job_id, poll=5.0, timeout=None, on_change=None, **_):
        on_change(JobStatus(job_id=job_id, state=JobState.PENDING))
        while not gate.is_set():
            await asyncio.sleep(0.05)
        return JobStatus(job_id=job_id, state=JobState.COMPLETED, raw_state="COMPLETED")

    async def status(job_id):
        return JobStatus(job_id=job_id, state=JobState.RUNNING)  # started meanwhile

    fake.wait, fake.status = wait, status
    with client:
        runner = client.app.state.runner
        cfg = client.app.state.config
        cfg.clusters["dev2"] = cfg.clusters["dev"].model_copy()
        runner.placer.monitor = _Monitor({"dev": _st("dev", [8]), "dev2": _st("dev2", [0])})
        auto = client.post("/api/runs", json={"product": "crashbox", "cluster": "auto"}).json()["id"]
        named = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev",
                                               "params": {"thickness": 2.0}}).json()["id"]
        _until(client, auto, "PENDING")
        _until(client, named, "PENDING")
        runner.move_after_s = 0.01
        time.sleep(0.05)
        runner.placer.monitor = _Monitor({"dev": _st("dev", [0]), "dev2": _st("dev2", [8])})
        assert client.portal.call(runner.move_waiting) == []
        assert fake.cancelled == []
        gate.set()
        wait_state(client, auto, DONE)
        wait_state(client, named, DONE)
