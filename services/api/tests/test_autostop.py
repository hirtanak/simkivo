from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS

from simkivo_api.autostop import AutoStop
from simkivo_api.clusters import ClusterRecord
from simkivo_api.db import Database, Run
from simkivo_api.events import Broker
from simkivo_scheduler.config import ClusterConfig, Config
from simkivo_scheduler.providers import ClusterState

CLOUD = {"scheduler": "slurm", "provider": "cyclecloud", "transport": {"type": "local"},
         "auto_stop_idle_minutes": 30,
         "cyclecloud": {"cluster_name": "c", "ssh": {"type": "ssh", "host": "h", "user": "u"}}}


class Provider:
    def __init__(self):
        self.st, self.stops, self.reads = ClusterState.READY, 0, 0

    async def state(self):
        self.reads += 1
        return self.st

    async def stop(self):
        self.stops += 1
        self.st = ClusterState.STOPPED


class Adapter:
    jobs = 0

    async def jobs_in_queue(self):
        if self.jobs is None:
            raise RuntimeError("squeue: slurmctld does not answer")
        return self.jobs


def setup(tmp_path, created_ago_min=120):
    db = Database(f"sqlite:///{tmp_path / 'a.db'}")
    config = Config(clusters={"cloud1": ClusterConfig.model_validate(CLOUD),
                              "dev": ClusterConfig.model_validate({"scheduler": "slurm",
                                                                   "transport": {"type": "local"}})})
    with db.session() as s:
        s.add(ClusterRecord(name="cloud1", config=CLOUD,
                            created_at=datetime.now(UTC) - timedelta(minutes=created_ago_min)))
        s.commit()
    prov = Provider()
    adapter = Adapter()
    runner = NS(cluster=lambda name: NS(provider=prov, adapter=adapter), adapter=adapter)
    events = []
    broker = Broker()
    broker.publish = events.append
    return AutoStop(db, config, runner, broker), db, prov, events


async def test_stops_an_idle_cluster_once(tmp_path):
    a, db, prov, events = setup(tmp_path)
    db.add(Run(owner_id="u", product="crashbox", cluster="cloud1", label="old", params={},
               options={}, state="COMPLETED", kpis={}, build_info={},
               finished_at=datetime.now(UTC) - timedelta(minutes=45)))
    await a.tick()
    assert prov.stops == 1 and events[0]["event"] == "stopped after 30 idle minutes"
    st = a.status("cloud1")
    assert st["idle_minutes"] >= 45 and st["stops_in_minutes"] == 0 and not st["busy"]
    await a.tick()  # already stopping/stopped: nothing more
    assert prov.stops == 1
    assert a.status("dev") is None  # on-premises: no cloud status


async def test_keeps_a_busy_or_recent_cluster(tmp_path):
    a, db, prov, _ = setup(tmp_path)
    run = db.add(Run(owner_id="u", product="crashbox", cluster="cloud1", label="now", params={},
                     options={}, state="RUNNING", kpis={}, build_info={}))
    await a.tick()
    assert prov.stops == 0 and a.status("cloud1")["busy"]
    db.update(run.id, state="COMPLETED")  # finished just now: 30 more minutes
    a.seen.clear()
    await a.tick()
    assert prov.stops == 0 and a.status("cloud1")["stops_in_minutes"] >= 29


async def test_new_or_started_cluster_is_not_stopped_at_once(tmp_path):
    a, _, prov, _ = setup(tmp_path, created_ago_min=5)  # registered 5 minutes ago, no runs
    await a.tick()
    assert prov.stops == 0
    (tmp_path / "b").mkdir()
    a2, _, prov2, _ = setup(tmp_path / "b", created_ago_min=500)
    a2.touch("cloud1")  # started by hand just now
    await a2.tick()
    assert prov2.stops == 0


async def test_peoples_own_jobs_keep_the_cluster_up(tmp_path):
    a, _, prov, _ = setup(tmp_path)
    a.runner.adapter.jobs = 2  # submitted with sbatch in a terminal
    await a.tick()
    assert prov.stops == 0 and a.status("cloud1")["stops_in_minutes"] >= 29
    a.touched.clear()
    a.runner.adapter.jobs = 0
    await a.tick()
    assert prov.stops == 1


async def test_a_scheduler_that_never_answers_does_not_keep_nodes_for_ever(tmp_path):
    a, _, prov, _ = setup(tmp_path)
    a.runner.adapter.jobs = None
    a.max_queue_failures = 3
    for _ in range(2):
        await a.tick()
    assert prov.stops == 0
    await a.tick()
    assert prov.stops == 1
