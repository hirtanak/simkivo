"""A study through Simkivo's API on a real scheduler, in an installation without Gmsh: two crash box designs
as one trial (a job array where the cluster allows it), meshed with MeshNavo, followed to the end, their
results fetched; then a retry of a run as an earlier version stored it, which is refused.

    uv run python infra/dev-cluster/check_api_study.py dev-slurm [--config examples/clusters.yaml]
"""

import argparse
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from simkivo_api.auth import Auth, load_secret
from simkivo_api.db import Database
from simkivo_api.main import create_app

OPTIONS = {"element_size_mm": 10}
DESIGNS = [{"thickness": 1.6}, {"thickness": 2.0, "beads": [{"z": 170, "faces": "x"}]}]


def ok(cond: bool, what: str) -> None:
    print(("ok    " if cond else "FAIL  ") + what, flush=True)
    if not cond:
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cluster")
    ap.add_argument("--config", default="examples/clusters.yaml")
    a = ap.parse_args()
    data = Path(tempfile.mkdtemp())
    Auth(Database(f"sqlite:///{data / 'simkivo.db'}"), load_secret(data)).set_password("check", "check api study", create=True)
    with TestClient(create_app(data, a.config), headers={"x-simkivo-csrf": "1"}) as client:
        def call(method: str, path: str, **body) -> dict:
            r = client.request(method, f"/api/{path}", **({"json": body} if body else {}))
            ok(r.status_code < 300, f"{method} {path.split('/')[0]}" + (f": {r.text}" if r.status_code >= 300 else ""))
            return r.json()

        call("POST", "auth/login", username="check", password="check api study")
        meshers = {p["name"]: p["meshers"] for p in client.get("/api/products").json()}
        ok(meshers["crashbox"]["meshnavo"] is None and all(
            "not installed" in (meshers[p]["gmsh"] or "") for p in ("crashbox", "bench_cylinder")),
           "MeshNavo is offered, Gmsh is not installed")
        study = call("POST", "studies", name="check", product="crashbox")["id"]
        trial = call("POST", f"studies/{study}/trials", kind="manual", cluster=a.cluster, options=OPTIONS, ntasks=1,
                     spec={"designs": DESIGNS})
        ids = [r["id"] for r in trial["runs"]]
        deadline = time.time() + 1200
        while True:
            runs = [client.get(f"/api/runs/{i}").json() for i in ids]
            if all(r["state"] in ("COMPLETED", "FAILED", "ERROR", "CANCELLED") for r in runs):
                break
            if time.time() > deadline:
                ok(False, f"not finished in time: {[r['state'] for r in runs]}")
            time.sleep(3)
        for r in runs:
            k = r["kpis"]
            ok(r["state"] == "COMPLETED" and k.get("crush_complete") == 1,
               f"{r['label']}: {r['state']}, crush {k.get('max_crush_mm')} mm, peak {k.get('peak_force_kN')} kN, "
               f"{r['build_info'].get('mesher_versions')} {r.get('error') or ''}")
            ok(r["build_info"]["mesher"] == "meshnavo", f"job {r['job_id']}, {r['build_info'].get('array') or 'no array'}")
            ok(client.get(f"/api/runs/{r['id']}/series").status_code == 200, "the time history is there")
        # as Simkivo 0.8.0 stored it
        client.app.state.db.update(ids[0], options={k: v for k, v in runs[0]["options"].items() if k != "mesher"})
        r = client.post(f"/api/runs/{ids[0]}/restart", json={"mode": "retry"})
        ok(r.status_code >= 400 and "--group gmsh" in r.text, "an earlier Gmsh run is not repeated with MeshNavo")
        ok(client.get(f"/api/runs/{ids[0]}").json()["kpis"]["max_crush_mm"] > 0, "its result can still be read")


if __name__ == "__main__":
    main()
