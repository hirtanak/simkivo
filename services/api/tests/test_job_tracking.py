"""Runs whose cluster stops answering, whose job the scheduler forgot, or that are cancelled while
they are submitted: the run's state must say what really happened to the job."""

import asyncio
import shutil
import time
from types import SimpleNamespace

import pytest
from conftest import FIXTURES, USER, wait_state
from simkivo_api.db import Run
from simkivo_api.runner import NO_DIR, RESULT_ARCHIVE
from simkivo_scheduler import JobState, JobStatus
from simkivo_scheduler.transport import CommandResult, LocalTransport, TransportError

DONE = {"COMPLETED", "FAILED", "ERROR", "CANCELLED"}
BODY = {"product": "crashbox", "cluster": "dev", "params": {"thickness": 1.8}}


def until(check, timeout=60):
    deadline = time.time() + timeout
    while not check():
        assert time.time() < deadline, "timed out"
        time.sleep(0.02)


def submit(client) -> str:
    r = client.post("/api/runs", json=BODY)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def scripted(fake, *steps):
    """cluster.wait plays the steps: a JobStatus is reported (the last one returned), an exception
    is a poll that failed."""
    async def wait(job_id, poll=5.0, timeout=None, on_change=None, on_error=None, **kw):
        fake.waits.append(kw)
        for s in steps:
            if isinstance(s, Exception):
                on_error(s)
            elif callable(s):
                await s()
            else:
                on_change(s)
        return s
    fake.waits = []
    fake.wait = wait


def status(state, **kw):
    return JobStatus(job_id="42", state=state, raw_state=state.value, **kw)


def test_a_run_survives_a_lost_connection_and_says_so(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    go = asyncio.Event()
    scripted(fake, status(JobState.RUNNING), TransportError("ssh u@h:22 failed"), go.wait,
             status(JobState.RUNNING), status(JobState.COMPLETED))
    with client:
        rid = submit(client)
        until(lambda: client.get(f"/api/runs/{rid}").json()["notice"])
        run = client.get(f"/api/runs/{rid}").json()
        assert run["state"] == "RUNNING" and "does not answer" in run["notice"] and "ssh u@h:22" in run["notice"]
        client.portal.call(go.set)
        run = wait_state(client, rid, DONE)
        assert (run["state"], run["notice"]) == ("COMPLETED", None)


def test_a_cluster_lost_for_too_long_ends_the_run_which_can_be_taken_up_again(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    scripted(fake, status(JobState.RUNNING), TransportError("no route"), TransportError("no route"),
             status(JobState.COMPLETED))
    with client:
        client.app.state.runner.lost_after = 0
        rid = submit(client)
        run = wait_state(client, rid, DONE)
        assert (run["state"], run["failure"]) == ("ERROR", "lost") and "Job 42 may still be there" in run["error"]
        scripted(fake, status(JobState.RUNNING), status(JobState.COMPLETED))
        r = client.post(f"/api/runs/{rid}/refetch")
        assert r.status_code == 200 and r.json()["error"] is None and r.json()["finished_at"] is None
        run = wait_state(client, rid, DONE)
        assert (run["state"], run["error"], run["failure"]) == ("COMPLETED", None, None)
        assert run["kpis"]["absorbed_energy_J"] > 2000 and len(fake.submitted) == 1  # no new job
        assert client.post(f"/api/runs/{rid}/refetch").status_code == 422  # nothing left to fetch


@pytest.mark.parametrize("last,state", [("[simkivo] end 2026-12-22T10:10:00+00:00\n", "COMPLETED"), ("", "FAILED")])
def test_a_job_the_scheduler_forgot_is_judged_by_its_log(make_client, tmp_path, last, state):
    res = tmp_path / "res"
    shutil.copytree(FIXTURES / "crashbox", res)
    for old in res.glob("job*.out"):
        old.unlink()
    (res / "job-42.out").write_text("[simkivo] start 2026-12-22T10:00:00+00:00 on n1 nprocs=4\n" + last)
    client, fake = make_client(res)
    scripted(fake, status(JobState.UNKNOWN, reason="gone", detail="the scheduler does not know this job any more"))
    with client:
        run = wait_state(client, submit(client), DONE)
        assert run["state"] == state and run["notice"] is None
        assert (run["error"] is None) if state == "COMPLETED" else "does not know job 42" in run["error"]


def test_a_failed_copy_is_tried_again_and_can_be_repeated_later(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    get, fails = fake.transport.get, [2]

    async def flaky(remote, local):
        if fails[0]:
            fails[0] -= 1
            local.write_bytes(b"\x1f\x8b cut off")
            if fails[0] % 2:
                raise TransportError("connection lost")
            return  # an incomplete archive
        await get(remote, local)
    fake.transport.get = flaky
    with client:
        client.app.state.runner.fetch_delays = (0.01, 0.01)
        assert wait_state(client, submit(client), DONE)["state"] == "COMPLETED"

        fails[0] = 3  # more often than it is tried
        rid = submit(client)
        run = wait_state(client, rid, DONE)
        assert (run["state"], run["failure"]) == ("ERROR", "fetch")
        assert "/w/job" in run["error"] and "could not be copied" in run["error"]
        assert client.post(f"/api/runs/{rid}/refetch").status_code == 200
        assert wait_state(client, rid, DONE)["state"] == "COMPLETED"


def test_a_missing_job_directory_is_not_a_run_without_results(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    run_cmd = fake.transport.run

    async def run(cmd, check=True):
        return CommandResult(NO_DIR, "", "") if RESULT_ARCHIVE in cmd else await run_cmd(cmd, check)
    fake.transport.run = run
    with client:
        client.app.state.runner.fetch_delays = ()
        r = wait_state(client, submit(client), DONE)
        assert (r["state"], r["failure"]) == ("ERROR", "fetch") and "/w/job is not there" in r["error"]


def test_the_results_are_packed_by_a_real_shell(make_client, tmp_path):
    client, _ = make_client(None)
    wd = tmp_path / "job dir"
    wd.mkdir()
    (wd / "job-9.out").write_text("log")
    with client:
        runner = client.app.state.runner
        run = Run(id="r9", product="crashbox", cluster="dev", job_id="9", workdir=str(wd))
        cluster = SimpleNamespace(transport=LocalTransport())
        res = client.portal.call(runner._transfer, run, cluster)
        assert [f.name for f in res.iterdir()] == ["job-9.out"]
        run.workdir = str(tmp_path / "nowhere")
        with pytest.raises(TransportError, match="is not there"):
            client.portal.call(runner._transfer, run, cluster)
        assert (res / "job-9.out").exists()  # what was there stays when a copy fails
        run.workdir = str(tmp_path / "empty")
        (tmp_path / "empty").mkdir()
        assert list(client.portal.call(runner._transfer, run, cluster).iterdir()) == []


@pytest.mark.parametrize("cancel_fails", [False, True])
def test_cancelling_during_the_submission_cancels_the_job(make_client, cancel_fails):
    client, fake = make_client(FIXTURES / "crashbox")
    orig, go = fake.submit, asyncio.Event()

    async def slow(spec, inputs=None):
        job = await orig(spec, inputs)  # the scheduler has it, its answer is still on the way
        await go.wait()
        return job
    fake.submit = slow
    if cancel_fails:
        async def refuse(job_id):
            raise TransportError("connection lost")
        fake.cancel = refuse
    with client:
        rid = submit(client)
        until(lambda: fake.submitted)
        assert client.post(f"/api/runs/{rid}/cancel").json()["state"] == "CANCELLED"
        client.portal.call(go.set)
        until(lambda: client.get(f"/api/runs/{rid}").json()["job_id"])
        until(lambda: client.get(f"/api/runs/{rid}").json()["error"] if cancel_fails else fake.cancelled)
        run = client.get(f"/api/runs/{rid}").json()
        assert (run["state"], run["job_id"]) == ("CANCELLED", "42")
        if cancel_fails:
            assert "job 42" in run["error"] and "cancel it on the cluster" in run["error"]
        else:
            assert fake.cancelled == ["42"] and run["error"] is None


def test_a_run_deleted_during_the_submission_leaves_no_job(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    orig, go = fake.submit, asyncio.Event()

    async def slow(spec, inputs=None):
        job = await orig(spec, inputs)
        await go.wait()
        return job
    fake.submit = slow
    with client:
        rid = submit(client)
        until(lambda: fake.submitted)
        client.post(f"/api/runs/{rid}/cancel")
        assert client.delete(f"/api/runs/{rid}").status_code == 204
        client.portal.call(go.set)
        until(lambda: fake.cancelled == ["42"])


def test_a_cancellation_the_cluster_did_not_take_is_reported(make_client):
    client, fake = make_client(None)
    with client:
        run = client.app.state.db.add(Run(owner_id=USER, product="crashbox", cluster="dev", params={}, options={},
                                          state="RUNNING", job_id="9", workdir="/w/x"))

        async def refuse(job_id):
            raise TransportError("connection lost")
        fake.cancel = refuse
        r = client.post(f"/api/runs/{run.id}/cancel")
        assert r.status_code == 502 and "try again" in r.json()["detail"]
        assert client.get(f"/api/runs/{run.id}").json()["state"] == "RUNNING"


def test_results_are_not_fetched_again_where_that_makes_no_sense(make_client):
    client, _ = make_client(None)
    with client:
        db = client.app.state.db

        def add(**kw):
            return db.add(Run(**{"owner_id": USER, "product": "crashbox", "cluster": "dev", "params": {},
                                 "options": {}, "state": "FAILED", "job_id": "9", "workdir": "/w/x", **kw})).id
        old = add()
        add(restart_of=old, restart_mode="resume")
        for rid, why in ((add(state="RUNNING"), "FAILED or ERROR"), (add(state="CANCELLED"), "FAILED or ERROR"),
                         (add(job_id=None), "never reached"), (add(cluster="away"), "no longer connected"),
                         (old, "newer run")):
            r = client.post(f"/api/runs/{rid}/refetch")
            assert r.status_code == 422 and why in r.json()["detail"], why
        assert client.post(f"/api/runs/{add(owner_id='alice')}/refetch").status_code == 404
