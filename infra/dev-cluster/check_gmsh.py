"""The products meshed with Gmsh, solved on the dev clusters. Every release runs this, although Gmsh is
neither installed by default nor released: earlier runs used it and must stay reproducible.

- Crash box without beads: Gmsh and MeshNavo make the same grid, so OpenCourant gives the same KPIs.
- Cylinder (DFG benchmark 2D-1): the drag coefficient of the reference solution, with OpenFOAM.

    uv sync --group gmsh && uv run python infra/dev-cluster/check_gmsh.py
"""

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from simkivo_model.kpi import crash_kpis
from simkivo_model.products import bench_cylinder
from simkivo_scheduler import Cluster, JobSpec, Resources, load_config

LOAD = {"mass_kg": 50.0, "velocity_ms": 10.0, "gap_mm": 0.5}
RUN = {"end_time_ms": 20.0, "th_dt_ms": 0.01}
CYLINDER = {"channel_length_m": 2.2, "channel_height_m": 0.41, "diameter_m": 0.1, "center_x_m": 0.2, "center_y_m": 0.2,
            "inlet_profile": "parabolic", "inlet_velocity_ms": 0.3, "kinematic_viscosity_m2s": 1e-3,
            "density_kgm3": 1.0, "ref_velocity_ms": 0.2}
CD = 5.5795  # Schaefer & Turek 1996


def ok(cond: bool, what: str) -> None:
    print(("ok    " if cond else "FAIL  ") + what, flush=True)
    if not cond:
        sys.exit(1)


def build(case: Path, *args: str) -> dict:
    """In a process of its own, as the API does it."""
    r = subprocess.run([sys.executable, "-m", "simkivo_model.cli", *args, "-o", str(case)],
                       text=True, capture_output=True, check=False)
    ok(r.returncode == 0, f"build {case.name}" + (f": {r.stderr}" if r.returncode else ""))
    return json.loads(r.stdout)


async def solve(cluster: Cluster, case: Path, command: str, files: list[str]) -> list[str]:
    """Run the case and return the text of its result files."""
    job = await cluster.submit(JobSpec(name=case.name, resources=Resources.spread(2, cluster.cfg.max_tasks_per_node),
                                       commands=[command]), inputs=case)
    state = (await cluster.wait(job.job_id, poll=5, timeout=1800)).state
    ok(str(getattr(state, "value", state)) == "COMPLETED", f"solve {case.name}: {state}")
    return [(await cluster.transport.run(f"cat {job.workdir}/{f}")).stdout for f in files]


async def main() -> None:
    config = load_config("examples/clusters.yaml")
    slurm, pbs = (Cluster.from_config(config, n) for n in ("dev-slurm", "dev-pbs"))
    root = Path(tempfile.mkdtemp())
    try:
        kpis = {}
        for mesher in ("gmsh", "meshnavo"):
            case = root / f"crashbox-{mesher}"
            info = build(case, "crashbox", "--mesher", mesher, "--load", json.dumps(LOAD), "--run", json.dumps(RUN))
            ok(info["mesher"] == mesher, f"meshed with {info['mesher']} {info['mesher_versions'][mesher]}")
            [history] = await solve(slurm, case, info["command"], ["CRASHBOXT01.csv"])
            kpis[mesher] = crash_kpis(history, LOAD["mass_kg"], LOAD["velocity_ms"], gap_mm=LOAD["gap_mm"],
                                      th_dt_ms=RUN["th_dt_ms"], end_time_ms=RUN["end_time_ms"])
        for k in ("max_crush_mm", "peak_force_kN", "mean_force_kN"):
            a, b = kpis["gmsh"][k], kpis["meshnavo"][k]
            ok(abs(b / a - 1) < 0.01, f"{k}: Gmsh {a:.4g}, MeshNavo {b:.4g}")

        case = root / "cylinder"
        info = build(case, "bench-cylinder", "--params", json.dumps(CYLINDER))
        texts = await solve(pbs, case, info["command"], [
            "postProcessing/forceCoeffs1/0/coefficient.dat", "postProcessing/forces1/0/force.dat",
            "postProcessing/surfaceProbes/0/p"])
        cd = bench_cylinder.kpis(*texts, bench_cylinder.CylinderParams.model_validate(CYLINDER))["Cd"]
        ok(abs(cd / CD - 1) < 0.01, f"Cd {cd:.4f} (reference {CD})")
    finally:
        await slurm.close()
        await pbs.close()


if __name__ == "__main__":
    asyncio.run(main())
