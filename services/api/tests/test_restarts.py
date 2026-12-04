from conftest import FIXTURES, USER, wait_state
from simkivo_api.db import Run
from simkivo_api.runner import job_usage
from simkivo_scheduler import JobState

DONE = {"COMPLETED", "FAILED", "ERROR", "CANCELLED"}


def test_walltime_failure_is_explained_and_retried_with_a_longer_limit(make_client):
    client, fake = make_client(FIXTURES / "crashbox", final=JobState.FAILED, reason="walltime")
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev", "label": "t1.8"})
        run = wait_state(client, r.json()["id"], DONE)
        assert (run["state"], run["failure"]) == ("FAILED", "walltime")
        assert "wall-clock limit (02:00:00)" in run["error"] and "Retry" in run["error"]

        # the crash box cannot continue a stopped job
        bad = client.post(f"/api/runs/{run['id']}/restart", json={"mode": "resume"})
        assert bad.status_code == 422 and "retry" in bad.json()["detail"]
        assert client.post(f"/api/runs/{run['id']}/restart",
                           json={"mode": "retry", "walltime": "4h"}).status_code == 422

        r = client.post(f"/api/runs/{run['id']}/restart", json={"mode": "retry", "walltime": "04:00:00"})
        assert r.status_code == 201, r.text
        retry = r.json()
        assert (retry["restart_of"], retry["restart_mode"], retry["walltime"]) == (run["id"], "retry", "04:00:00")
        assert retry["label"] == "t1.8 · retry 1"
        wait_state(client, retry["id"], DONE)
        spec, files = fake.submitted[-1]
        assert spec.resources.walltime == "04:00:00" and files  # a fresh case was built and uploaded

        again = client.post(f"/api/runs/{retry['id']}/restart", json={"mode": "retry"}).json()
        assert again["label"] == "t1.8 · retry 2" and again["walltime"] == "04:00:00"  # carried over
        wait_state(client, again["id"], DONE)


def test_resume_reuses_the_job_directory(make_client):
    client, fake = make_client(None)
    with client:
        db = client.app.state.db
        old = db.add(Run(owner_id=USER, product="motorbike_les", cluster="dev", ntasks=8,
                         params={}, options={}, label="DDES 10 s", state="FAILED", failure="walltime",
                         job_id="77", workdir="/w/les-run", kpis={}, build_info={
                             "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_motorbike_les.sh"}))
        r = client.post(f"/api/runs/{old.id}/restart", json={"mode": "resume", "walltime": "48:00:00"})
        assert r.status_code == 201, r.text
        new = r.json()
        assert (new["workdir"], new["restart_mode"], new["label"]) == ("/w/les-run", "resume", "DDES 10 s · resume 1")
        wait_state(client, new["id"], DONE)  # no fixture results: ends in an error, after submitting
        spec, files = fake.submitted[0]
        assert spec.workdir == "/w/les-run" and files == []  # same directory, nothing rebuilt
        assert spec.resources.walltime == "48:00:00" and spec.commands == [old.build_info["command"]]
        # PBS writes job.out under a fixed name: the stopped job's log is kept first
        assert any("mv job.out job-77.out" in c for c in fake.transport.commands)

        # only one run may work in a job directory; a completed run has nothing to continue
        db.update(new["id"], state="RUNNING")
        busy = client.post(f"/api/runs/{old.id}/restart", json={"mode": "resume"})
        assert busy.status_code == 422 and "already working" in busy.json()["detail"]
        db.update(new["id"], state="COMPLETED")
        done = client.post(f"/api/runs/{new['id']}/restart", json={"mode": "resume"})
        assert done.status_code == 422 and "completed" in done.json()["detail"]
        # a chain continues from its newest run, never twice from the same one
        twice = client.post(f"/api/runs/{old.id}/restart", json={"mode": "resume"})
        assert twice.status_code == 422 and "resume that run instead" in twice.json()["detail"]
        active = db.add(Run(owner_id=USER, product="crashbox", cluster="dev", label="x", params={},
                            options={}, state="RUNNING", kpis={}, build_info={}))
        assert client.post(f"/api/runs/{active.id}/restart", json={"mode": "retry"}).status_code == 422


def test_usage_counts_only_this_jobs_log(tmp_path):
    (tmp_path / "job-77.out").write_text("[simkivo] start 2026-12-01T00:00:00+00:00\n"
                                         "[simkivo] end 2026-12-01T10:00:00+00:00\n")
    (tmp_path / "job-78.out").write_text("[simkivo] start 2026-12-02T00:00:00+00:00\n"
                                         "[simkivo] end 2026-12-02T02:00:00+00:00\n")
    assert job_usage(tmp_path, 4, None, "78")["wall_s"] == 7200
    assert job_usage(tmp_path, 4, None, "78.pbs")["core_hours"] == 8


def test_superseded_failures_are_not_counted_in_the_study(make_client):
    client, _ = make_client(FIXTURES / "crashbox", final=JobState.FAILED)
    with client:
        st = client.post("/api/studies", json={"name": "S", "product": "crashbox"}).json()
        body = {"kind": "manual", "cluster": "dev", "spec": {"designs": [{"thickness": 1.8}]}}
        run = client.post(f"/api/studies/{st['id']}/trials", json=body).json()["runs"][0]
        wait_state(client, run["id"], DONE)
        assert client.get(f"/api/studies/{st['id']}").json()["failed"] == 1
        retry = client.post(f"/api/runs/{run['id']}/restart", json={"mode": "retry"}).json()
        assert retry["study_id"] == st["id"] and retry["trial_id"] == run["trial_id"]
        wait_state(client, retry["id"], DONE)
        s = client.get(f"/api/studies/{st['id']}").json()
        assert (s["runs"], s["failed"]) == (2, 1)  # the retry failed too; the original no longer counts


def test_a_broken_3d_view_does_not_fail_the_run(make_client, monkeypatch):
    from conftest import FIXTURES

    def boom(*a, **k):
        raise AttributeError("'NoneType' object has no attribute 'GetData'")
    monkeypatch.setattr("simkivo_api.runner.Runner._write_meshes", boom)
    client, _ = make_client(FIXTURES / "crashbox")
    with client:
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"}).json()
        run = wait_state(client, r["id"], DONE)
        assert run["state"] == "COMPLETED" and run["kpis"]["_warnings"] == ["3D view could not be built"]
        assert run["kpis"]["absorbed_energy_J"] > 2000
