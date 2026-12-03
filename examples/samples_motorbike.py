"""Reproduce the motorBike sample cases through the Simkivo API, so they appear in the dashboard.

    A   motorbike_les     10 s transient DDES of the OpenFOAM motorBike (8 ranks, ~6.5 h)
    B1  motorbike_screen  windscreen study: stock screen + 10 Latin-hypercube designs (4 ranks,
                          ~3-5 min each); compare them on the Study page
    C1  motorbike_splash  2 s of water dumped on the bike, interFoam VOF (5 ranks, ~25 min)

Run on the Simkivo server (the API listens on 127.0.0.1:8000) while the services are up:

    uv run python examples/samples_motorbike.py --user NAME                 # all three samples
    uv run python examples/samples_motorbike.py --user NAME --only b1 --wait
    uv run python examples/samples_motorbike.py --user NAME --quick --wait  # short versions
    uv run python examples/samples_motorbike.py --dry-run                   # show, submit nothing

The password is read from $SIMKIVO_PASSWORD or asked for. Default clusters are the local Docker
dev clusters (A, C1: dev-slurm; B1: dev-pbs); --cluster sends everything to one cluster.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import time

import httpx
from simkivo_model.products.motorbike_screen import latin_hypercube

TERMINAL = {"COMPLETED", "FAILED", "ERROR", "CANCELLED"}
SCREEN_OPTIONS = {"iterations": 500, "velocity_ms": 20.0}


def samples(quick: bool) -> dict[str, list[dict]]:
    """Run requests per sample, exactly as the published results were produced (or shortened)."""
    # fixed seed: always the same 10 designs; --quick takes the first 3 of them
    designs = latin_hypercube(10)[: 3 if quick else 10]
    screen_opts = {**SCREEN_OPTIONS, "iterations": 100} if quick else SCREEN_OPTIONS
    b1 = [{"product": "motorbike_screen", "label": "B1 baseline (stock)", "ntasks": 4,
           "params": {"stock": True}, "options": screen_opts}]
    for i, p in enumerate(designs, 1):
        b1.append({"product": "motorbike_screen", "ntasks": 4, "options": screen_opts,
                   "label": f"B1 D{i:02d} L{p.length:.2f} R{p.rake_deg:.0f} W{p.width:.2f}",
                   "params": p.model_dump()})
    return {
        "a": [{"product": "motorbike_les", "ntasks": 8,
               "label": "A motorBike DDES " + ("1 s (quick)" if quick else "10 s"),
               "params": ({"end_time": 1.0, "avg_start": 0.5, "steady_iterations": 100}
                          if quick else {"end_time": 10.0, "max_co": 1.5})}],
        "b1": b1,
        "c1": [{"product": "motorbike_splash", "ntasks": 5,
                "label": "C1 water splash " + ("0.5 s (quick)" if quick else "2 s"),
                "params": {"end_time": 0.5} if quick else {}}],
    }


DEFAULT_CLUSTER = {"a": "dev-slurm", "b1": "dev-pbs", "c1": "dev-slurm"}


def login(api: str, user: str) -> httpx.Client:
    client = httpx.Client(base_url=api, headers={"x-simkivo-csrf": "1"}, timeout=60)
    password = os.environ.get("SIMKIVO_PASSWORD") or getpass.getpass(f"password for {user}: ")
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    if r.status_code != 200:
        sys.exit(f"login failed: {r.status_code} {r.text}")
    return client


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--api", default=os.environ.get("SIMKIVO_API_URL", "http://127.0.0.1:8000"))
    ap.add_argument("--user", help="dashboard login (simkivo-api user add NAME)")
    ap.add_argument("--only", nargs="+", choices=["a", "b1", "c1"], default=["a", "b1", "c1"])
    ap.add_argument("--cluster", help="run every sample on this cluster")
    ap.add_argument("--ntasks", type=int, help="MPI ranks for every run (default per sample)")
    ap.add_argument("--quick", action="store_true",
                    help="short versions for a first try: A 1 s, B1 3 designs x 100 iterations, "
                         "C1 0.5 s")
    ap.add_argument("--wait", action="store_true", help="wait and print the KPIs")
    ap.add_argument("--dry-run", action="store_true", help="print the requests, submit nothing")
    a = ap.parse_args()

    plan = [(key, {**req, "cluster": a.cluster or DEFAULT_CLUSTER[key],
                   **({"ntasks": a.ntasks} if a.ntasks else {})})
            for key, reqs in samples(a.quick).items() if key in a.only for req in reqs]
    for key, req in plan:
        print(f"{key.upper():3} {req['cluster']:10} {req['ntasks']:>3} ranks  {req['label']}")
    if a.dry_run:
        return
    if not a.user:
        sys.exit("--user is required (the dashboard login that will own the runs)")

    client = login(a.api, a.user)
    ids: dict[str, str] = {}
    for _, req in plan:
        r = client.post("/api/runs", json=req)
        if r.status_code != 201:
            sys.exit(f"submit failed for {req['label']}: {r.status_code} {r.text}")
        ids[r.json()["id"]] = req["label"]
        print(f"submitted {r.json()['id']}  {req['label']}")
    print("\nFollow them in the dashboard: Runs page"
          + ("; B1 comparison: /study?product=motorbike_screen&prefix=B1" if "b1" in a.only else ""))
    if not a.wait:
        return

    columns = {p["name"]: p["kpi_columns"] for p in client.get("/api/products").json()}
    pending = set(ids)
    while pending:
        time.sleep(30)
        for rid in sorted(pending):
            run = client.get(f"/api/runs/{rid}").json()
            if run["state"] not in TERMINAL:
                continue
            pending.discard(rid)
            kpis = ", ".join(f"{c['key']}={run['kpis'][c['key']]:g}"
                             for c in columns[run["product"]] if c["key"] in run["kpis"])
            print(f"{run['state']:9} {rid}  {ids[rid]}  {kpis or run.get('error') or ''}")


if __name__ == "__main__":
    main()
