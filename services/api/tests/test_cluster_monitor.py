"""Cluster monitor: readings, change events, and the load endpoints."""

import asyncio

from conftest import FIXTURES
from simkivo_api.cluster_monitor import ClusterState, changes
from simkivo_scheduler.models import Capacity, NodeLoad


def _cap(free=(8.0, 8.0), up=(True, True), pending=0):
    return Capacity(nodes=[NodeLoad(name=f"n{i}", up=u, cpus=8, free_cpus=f if u else 0)
                           for i, (f, u) in enumerate(zip(free, up, strict=True))], pending_jobs=pending)


def test_changes_between_readings():
    first = ClusterState("c", checked_at="t1", status="ok", nodes_up=2, solvers=["su2-8.5.0"])
    assert [k for k, _ in changes(ClusterState("c"), first)] == ["first_reading"]
    assert changes(first, ClusterState("c", checked_at="t2", status="ok", nodes_up=2, solvers=["su2-8.5.0"])) == []
    down = ClusterState("c", checked_at="t2", status="unreachable", error="timeout", solvers=["su2-8.5.0"])
    assert changes(first, down) == [("status", {"from": "ok", "to": "unreachable", "error": "timeout"})]
    fewer = ClusterState("c", checked_at="t2", status="ok", nodes_up=1, nodes_total=2,
                         solvers=["calculix-2.24", "su2-8.5.0"])
    kinds = dict(changes(first, fewer))
    assert kinds["nodes"] == {"from": 2, "to": 1, "of": 2}
    assert kinds["solvers"] == {"added": ["calculix-2.24"], "removed": []}


def test_monitor_reads_and_records(make_client):
    client, fake = make_client(FIXTURES / "crashbox")
    caps = [_cap(), _cap(up=(True, False), pending=3)]

    async def capacity():
        c = caps.pop(0) if caps else None
        if c is None:
            raise ConnectionError("no route to host")
        return c

    async def installed_solvers():
        return ["su2-8.5.0"]

    fake.capacity, fake.installed_solvers = capacity, installed_solvers
    with client:
        mon = client.app.state.monitor
        st = asyncio.run(mon.refresh("dev"))
        assert st.status == "ok" and st.cpus_free == 16 and st.free_ranks == [8, 8] and st.solvers == ["su2-8.5.0"]
        st = asyncio.run(mon.refresh("dev"))
        assert st.status == "partial" and st.nodes_up == 1 and st.pending_jobs == 3
        st = asyncio.run(mon.refresh("dev"))
        assert st.status == "unreachable" and "no route" in st.error
        assert st.solvers == ["su2-8.5.0"]  # kept from the last reading

        load = client.get("/api/clusters/load").json()
        assert [x["name"] for x in load] == ["dev"] and load[0]["status"] == "unreachable"
        assert client.get("/api/clusters").json()[0]["load"]["status"] == "unreachable"
        events = client.get("/api/clusters/dev/events").json()
        assert [e["kind"] for e in events] == ["status", "status", "first_reading"]
        assert events[0]["detail"]["to"] == "unreachable"
        assert client.get("/api/clusters/nope/events").status_code == 404


def test_refresh_endpoint_reads_solvers(make_client):
    client, fake = make_client(FIXTURES / "crashbox")

    async def capacity():
        return _cap(free=(2.0, 8.0))

    async def installed_solvers():
        return ["calculix-2.24"]

    fake.capacity, fake.installed_solvers = capacity, installed_solvers
    with client:
        r = client.post("/api/clusters/dev/load").json()
        assert r["status"] == "ok" and r["free_ranks"] == [8, 2] and r["solvers"] == ["calculix-2.24"]


def test_a_cluster_without_capacity_reading_is_unknown(make_client):
    client, fake = make_client(FIXTURES / "crashbox")

    async def capacity():
        raise NotImplementedError("slurm cannot read its capacity here")

    fake.capacity = capacity
    with client:
        st = client.post("/api/clusters/dev/load").json()
        assert st["status"] == "unknown" and "capacity" in st["error"]
