"""Deleting a run's job directory on the cluster, and reading results without holding up the API."""

import dataclasses
import subprocess
import threading

import pytest
from conftest import FIXTURES, USER, wait_state
from simkivo_api.db import Run
from simkivo_api.products import PRODUCTS
from simkivo_api.runner import NOT_A_JOB_DIR, delete_command
from simkivo_scheduler import JobState, JobStatus
from simkivo_scheduler.transport import LocalTransport, TransportError


def job(root, name, *elements):
    d = root / name
    d.mkdir(parents=True)
    (d / "job.sh").write_text("")
    for e in elements:
        (d / e).mkdir()
        (d / e / "job.out").write_text("x")
    return d


def sh(workdir, root):
    return subprocess.run(["bash", "-lc", delete_command(str(workdir), str(root))],
                          capture_output=True, check=False).returncode


def test_only_job_directories_below_the_job_root_are_deleted(tmp_path):
    root = tmp_path / "simkivo jobs"
    a, b = job(root, "a b"), job(root, "b")
    assert sh(a, root) == 0 and not a.exists() and b.exists()
    assert sh(a, root) == 0  # already gone

    outside = job(tmp_path, "outside")
    (root / "link").symlink_to(outside)
    (root / "notes").mkdir()  # no job script: not made by Simkivo
    (root / "job.sh").write_text("")
    for bad in (outside, root / "link", root / "notes", root, root / "b" / ".." / ".." / "outside", tmp_path):
        assert sh(bad, root) == NOT_A_JOB_DIR, bad
    assert outside.exists() and b.exists() and (root / "notes").exists()
    assert sh(b, tmp_path / "missing root") == 1 and b.exists()


def test_the_last_element_takes_its_job_array_along(tmp_path):
    arr = job(tmp_path, "trial", "d0", "d1", "d10")
    for d in ("d1", "d10"):
        assert sh(arr / d, tmp_path) == 0 and not (arr / d).exists() and (arr / "job.sh").exists()
    assert sh(arr / "d0", tmp_path) == 0 and not arr.exists()


@pytest.fixture
def cluster(make_client, tmp_path):
    client, fake = make_client(None)
    fake.transport = LocalTransport()
    fake.job = JobStatus(job_id="9", state=JobState.UNKNOWN, reason="gone")

    async def status(job_id):
        return fake.job
    fake.status = status
    with client:
        client.app.state.config.clusters["dev"].workdir_root = str(tmp_path / "jobs")

        def add(path, **kw):
            return client.app.state.db.add(Run(**{
                "owner_id": USER, "product": "crashbox", "cluster": "dev", "params": {}, "options": {},
                "state": "FAILED", "job_id": "9", "workdir": str(path), **kw})).id
        yield client, fake, tmp_path / "jobs", add


def test_a_run_is_deleted_with_or_without_its_job_directory(cluster):
    client, _, root, add = cluster
    keep, drop = job(root, "keep"), job(root, "drop")
    assert client.delete(f"/api/runs/{add(keep)}").status_code == 204 and keep.exists()
    rid = add(drop)
    assert client.delete(f"/api/runs/{rid}?cluster_files=true").status_code == 204 and not drop.exists()
    assert client.get(f"/api/runs/{rid}").status_code == 404
    # nothing on a cluster: a run that was never submitted
    assert client.delete(f"/api/runs/{add(root, job_id=None, workdir=None)}?cluster_files=true").status_code == 204


def test_a_job_directory_in_use_stays(cluster):
    client, fake, root, add = cluster
    d = job(root, "les")
    old, new = add(d), add(d, state="RUNNING", restart_mode="resume")
    assert client.delete(f"/api/runs/{old}?cluster_files=true").status_code == 204 and d.exists()
    client.app.state.db.update(new, state="ERROR")
    fake.job = JobStatus(job_id="9", state=JobState.RUNNING)  # given up here, still running there
    r = client.delete(f"/api/runs/{new}?cluster_files=true")
    assert r.status_code == 409 and "still RUNNING" in r.json()["detail"]
    fake.job = JobStatus(job_id="9", state=JobState.UNKNOWN, reason="no_answer")
    assert client.delete(f"/api/runs/{new}?cluster_files=true").status_code == 502
    assert d.exists() and client.get(f"/api/runs/{new}").status_code == 200


def test_the_run_stays_when_its_job_directory_cannot_be_deleted(cluster):
    client, fake, root, add = cluster
    root.mkdir()
    rid = add(root / "x")

    class Down(LocalTransport):
        async def run(self, cmd, check=True, input=None):
            raise TransportError("connection refused")
    fake.transport = Down()
    r = client.delete(f"/api/runs/{rid}?cluster_files=true")
    assert r.status_code == 502 and "the run was kept" in r.json()["detail"]
    fake.transport = LocalTransport()
    outside = job(root.parent, "elsewhere")
    rid2 = add(outside)
    r = client.delete(f"/api/runs/{rid2}?cluster_files=true")
    assert r.status_code == 409 and "by hand" in r.json()["detail"] and outside.exists()
    rid3 = add(root / "y", cluster="away")
    assert client.delete(f"/api/runs/{rid3}?cluster_files=true").status_code == 409
    for i in (rid, rid2, rid3):
        assert client.get(f"/api/runs/{i}").status_code == 200


def test_results_are_read_outside_the_event_loop(make_client, monkeypatch):
    client, _ = make_client(FIXTURES / "crashbox")
    seen, p = {}, PRODUCTS["crashbox"]

    def spy(name):
        fn = getattr(p, name)

        def call(*a):
            seen[name] = threading.current_thread()
            return fn(*a)
        return call
    monkeypatch.setitem(PRODUCTS, "crashbox", dataclasses.replace(p, kpis=spy("kpis"), series=spy("series")))
    with client:
        async def loop_thread():
            return threading.current_thread()
        loop = client.portal.call(loop_thread)
        r = client.post("/api/runs", json={"product": "crashbox", "cluster": "dev"})
        assert wait_state(client, r.json()["id"], {"COMPLETED", "FAILED", "ERROR"})["state"] == "COMPLETED"
    assert set(seen) == {"kpis", "series"} and loop not in seen.values()
