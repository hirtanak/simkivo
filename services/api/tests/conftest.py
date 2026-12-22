import asyncio
import tarfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from simkivo_api.auth import Auth, load_secret
from simkivo_api.db import Database
from simkivo_api.main import create_app
from simkivo_api.runner import NO_RESULTS, RESULT_ARCHIVE, Runner
from simkivo_scheduler import JobState, JobStatus, SubmittedJob
from simkivo_scheduler.providers import OnPremProvider
from simkivo_scheduler.transport import CommandResult

FIXTURES = Path(__file__).parent / "fixtures"


class FakeTransport:
    def __init__(self, result_dir: Path | None) -> None:
        self.result_dir = result_dir
        self.commands: list[str] = []

    async def run(self, cmd: str, check: bool = True) -> CommandResult:
        self.commands.append(cmd)
        if self.result_dir is None and RESULT_ARCHIVE in cmd:
            return CommandResult(NO_RESULTS, "", "")
        return CommandResult(0, "tail text\n", "")

    async def get(self, remote: str, local: Path) -> None:
        if self.result_dir is None:
            raise FileNotFoundError(remote)
        with tarfile.open(local, "w:gz") as tar:
            for f in self.result_dir.iterdir():
                tar.add(f, arcname=f.name)

    async def close(self) -> None:
        pass


class FakeAdapter:
    @staticmethod
    def array_element(array_id, index):
        return f"{array_id}_{index}"


class FakeCluster:
    def __init__(self, result_dir: Path | None, final: JobState = JobState.COMPLETED,
                 reason: str | None = None) -> None:
        self.transport = FakeTransport(result_dir)
        self.final, self.reason = final, reason
        self.provider = OnPremProvider("dev", None)
        self.submitted = []
        self.cancelled = []
        self.adapter = FakeAdapter()

    async def submit(self, spec, inputs=None) -> SubmittedJob:
        if spec.workdir:  # resubmitted into an existing job directory: nothing to upload
            assert inputs is None
            self.submitted.append((spec, []))
            return SubmittedJob(job_id=str(42 + len(self.submitted)), cluster="dev",
                                workdir=spec.workdir, script_path=f"{spec.workdir}/job.sh")
        if spec.array_size:  # a job array: the cases d0, d1, ... in one archive
            with tarfile.open(inputs) as tar:
                tops = sorted({n.split("/")[0] for n in tar.getnames()})
            assert tops == [f"d{i}" for i in range(spec.array_size)]
            self.submitted.append((spec, tops))
            return SubmittedJob(job_id="77", cluster="dev", workdir="/w/trial", script_path="/w/trial/job.sh")
        assert inputs is not None and any(inputs.iterdir())  # case was built
        self.submitted.append((spec, sorted(p.name for p in inputs.iterdir())))
        return SubmittedJob(job_id="42", cluster="dev", workdir="/w/job", script_path="/w/job.sh")

    async def wait(self, job_id, poll=5.0, timeout=None, on_change=None, **_) -> JobStatus:
        for s in (JobState.PENDING, JobState.RUNNING):
            on_change(JobStatus(job_id=job_id, state=s))
            await asyncio.sleep(0)
        return JobStatus(job_id=job_id, state=self.final, raw_state=self.final.value,
                         reason=self.reason)

    async def cancel(self, job_id) -> None:
        self.cancelled.append(job_id)

    async def close(self) -> None:
        pass


USER, PASSWORD = "tester", "correct horse battery"


def add_user(data_dir: Path, name: str = USER, password: str = PASSWORD, role: str = "member") -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    auth = Auth(Database(f"sqlite:///{data_dir / 'simkivo.db'}"), load_secret(data_dir))
    auth.set_password(name, password, create=True)
    if role != "member":
        auth.update_user(name, role=role)


class LoggedInClient(TestClient):
    """TestClient that logs in on enter and sends the CSRF header like the dashboard does."""

    def __init__(self, app, user=USER, password=PASSWORD):
        super().__init__(app, headers={"x-simkivo-csrf": "1"})
        self._creds = (user, password)

    def __enter__(self):
        client = super().__enter__()
        r = self.post("/api/auth/login", json={"username": self._creds[0], "password": self._creds[1]})
        assert r.status_code == 200, r.text
        return client


@pytest.fixture
def make_client(tmp_path):
    clusters = tmp_path / "clusters.yaml"
    clusters.write_text("clusters:\n  dev:\n    scheduler: slurm\n    transport: {type: local}\n")

    def factory(result_dir: Path | None, final=JobState.COMPLETED, llm=None, reason=None,
                cloud_loader=None, admin=False):
        fake = FakeCluster(result_dir, final, reason)

        def runner_factory(db, config, data_dir, broker):
            return Runner(db, config, data_dir, broker, cluster_factory=lambda name: fake)

        if not (tmp_path / "data" / "simkivo.db").exists():
            add_user(tmp_path / "data", role="admin" if admin else "member")
        app = create_app(tmp_path / "data", str(clusters), runner_factory=runner_factory,
                         llm_factory=llm, cloud_loader=cloud_loader)
        return LoggedInClient(app), fake
    return factory


def wait_state(client, run_id, states, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/runs/{run_id}").json()
        if r["state"] in states:
            return r
        time.sleep(0.2)
    raise AssertionError(f"run stuck in {r['state']}: {r.get('error')}")


