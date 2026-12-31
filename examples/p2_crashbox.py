"""P2 demo: crash box variants -> CadQuery -> MeshNavo or Gmsh -> OpenCourant deck -> cluster -> KPIs.

    uv run python examples/p2_crashbox.py --cluster dev-slurm [--mesher gmsh]
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from simkivo_model.kpi import crash_kpis, engine_status
from simkivo_model.meshers import DEFAULT, load_mesher, mesh_step_shell
from simkivo_model.opencourant_deck import ImpactLoad, RunControl, write_deck
from simkivo_model.products.crashbox import Bead, CrashBoxParams, export
from simkivo_scheduler import Cluster, JobSpec, Resources, load_config

VARIANTS = {
    "plain": CrashBoxParams(),
    "beads": CrashBoxParams(beads=[Bead(z=170, faces="x"), Bead(z=140, faces="y")]),
    "t2.0": CrashBoxParams(thickness=2.0),
}
LOAD = ImpactLoad(mass_kg=50, velocity_ms=10)
RUN = RunControl(end_time_ms=20)


def build(name: str, p: CrashBoxParams, root: Path, size: float, mesher: str = DEFAULT) -> tuple[Path, dict]:
    case = root / name
    case.mkdir(parents=True, exist_ok=True)
    load_mesher(mesher)  # before CadQuery, which the export loads
    export(p, str(case / "midsurface.step"))
    mesh, info = mesh_step_shell(case / "midsurface.step", size, mesher)
    starter, _ = write_deck(case, "CRASHBOX", mesh, p.thickness, load=LOAD, run=RUN,
                            title=f"crashbox {name}")
    (case / "params.json").write_text(p.model_dump_json(indent=2))
    return starter, mesh.quality() | {"mesher": info["mesher_versions"]}


async def run_case(cluster: Cluster, name: str, case: Path, ntasks: int) -> dict:
    spec = JobSpec(name=f"crashbox-{name}", resources=Resources.spread(ntasks, cluster.cfg.max_tasks_per_node),
                   commands=["$SIMKIVO_SOLVERS/opencourant/run.sh CRASHBOX_0000.rad"])
    job = await cluster.submit(spec, inputs=case)
    st = await cluster.wait(job.job_id, poll=5)
    out = await cluster.transport.run(f"cat {job.workdir}/CRASHBOX_0001.out", check=False)
    th = await cluster.transport.run(f"cat {job.workdir}/CRASHBOXT01.csv", check=False)
    res = {"job": job.job_id, "state": st.state, **engine_status(out.stdout)}
    if th.returncode == 0 and th.stdout:
        res |= crash_kpis(th.stdout, LOAD.mass_kg, LOAD.velocity_ms, gap_mm=LOAD.gap_mm,
                           th_dt_ms=RUN.th_dt_ms, end_time_ms=RUN.end_time_ms)
    return res


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", default="dev-slurm")
    ap.add_argument("--config", default="examples/clusters.yaml")
    ap.add_argument("--ntasks", type=int, default=4)
    ap.add_argument("--size", type=float, default=5.0, help="element size [mm]")
    ap.add_argument("--mesher", choices=("meshnavo", "gmsh"), default=DEFAULT)
    ap.add_argument("--out", default="runs/crashbox")
    ap.add_argument("--only", nargs="*", help="variant names")
    a = ap.parse_args()

    root = Path(a.out)
    names = a.only or list(VARIANTS)
    meshes = {}
    for n in names:
        _, meshes[n] = build(n, VARIANTS[n], root, a.size, a.mesher)
        print(f"[build] {n}: {meshes[n]['elements']} shells, quad {meshes[n]['quad_ratio']:.0%}, "
              f"mesher {meshes[n]['mesher']}")

    cluster = Cluster.from_config(load_config(a.config), a.cluster)
    try:
        results = await asyncio.gather(*(run_case(cluster, n, root / n, a.ntasks) for n in names))
    finally:
        await cluster.close()

    summary = {n: {"mesh": meshes[n], **r} for n, r in zip(names, results)}
    (root / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    keys = ["state", "cycles", "absorbed_energy_J", "max_crush_mm", "peak_force_kN",
            "mean_force_kN", "crush_force_efficiency"]
    print("\n" + f"{'variant':10}" + "".join(f"{k[:14]:>16}" for k in keys))
    for n, r in summary.items():
        print(f"{n:10}" + "".join(f"{r.get(k, '-')!s:>16}" for k in keys))


if __name__ == "__main__":
    asyncio.run(main())
