"""P2 demo: Ahmed body slant-angle study -> CadQuery -> OpenFOAM (snappy + simpleFoam) -> Cd.

    uv run python examples/p2_ahmed.py --cluster dev-pbs --angles 25 35
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from simkivo_model.kpi import force_coeffs
from simkivo_model.openfoam_case import ExternalAeroSetup, write_case
from simkivo_model.products.ahmed import AhmedParams, export_obj
from simkivo_scheduler import Cluster, JobSpec, Resources, load_config

# Ahmed et al. (1984), with stilts, Re = 4.29e6 (U = 60 m/s)
EXPERIMENT_CD = {0: 0.250, 5: 0.231, 12.5: 0.230, 25: 0.285, 30: 0.378, 35: 0.260}


def build(angle: float, root: Path, iterations: int, velocity: float) -> Path:
    p = AhmedParams(slant_angle=angle)
    case = root / f"slant{angle:g}"
    info = export_obj(p, case / "body.obj")
    setup = ExternalAeroSetup(
        velocity=velocity, aref=p.frontal_area_m2, lref=p.length / 1000,
        cofr=(p.length / 2000, 0, 0), iterations=iterations,
    )
    write_case(case, case / "body.obj", setup)
    (case / "body.obj").unlink()
    (case / "params.json").write_text(p.model_dump_json(indent=2))
    print(f"[build] slant {angle:g} deg: {info['triangles']} triangles, Aref={setup.aref:.4f} m2")
    return case


async def run_case(cluster: Cluster, angle: float, case: Path, ntasks: int) -> dict:
    spec = JobSpec(name=f"ahmed-{angle:g}", resources=Resources.spread(ntasks, cluster.cfg.max_tasks_per_node,
                   walltime="04:00:00"), commands=["/opt/solvers/openfoam/run_external_aero.sh"])
    job = await cluster.submit(spec, inputs=case)
    st = await cluster.wait(job.job_id, poll=15)
    res = {"job": job.job_id, "state": st.state}
    coeff = await cluster.transport.run(
        f"cat {job.workdir}/postProcessing/forceCoeffs1/0/coefficient.dat", check=False)
    cells = await cluster.transport.run(
        f"grep -h 'cells:' {job.workdir}/log.checkMesh* | head -1", check=False)
    if coeff.returncode == 0:
        res |= force_coeffs(coeff.stdout)
    res["cells"] = cells.stdout.split()[-1] if cells.stdout.strip() else None
    res["experiment_Cd"] = EXPERIMENT_CD.get(angle)
    return res


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", default="dev-pbs")
    ap.add_argument("--config", default="examples/clusters.yaml")
    ap.add_argument("--angles", type=float, nargs="+", default=[25, 35])
    ap.add_argument("--ntasks", type=int, default=4)
    ap.add_argument("--iterations", type=int, default=300)
    ap.add_argument("--velocity", type=float, default=40.0)
    ap.add_argument("--out", default="runs/ahmed")
    a = ap.parse_args()

    root = Path(a.out)
    cases = {ang: build(ang, root, a.iterations, a.velocity) for ang in a.angles}
    cluster = Cluster.from_config(load_config(a.config), a.cluster)
    try:
        results = await asyncio.gather(
            *(run_case(cluster, ang, c, a.ntasks) for ang, c in cases.items()))
    finally:
        await cluster.close()
    summary = {f"{ang:g}": r for ang, r in zip(cases, results)}
    (root / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    print(f"\n{'slant':>6}{'state':>12}{'cells':>10}{'iters':>7}{'Cd':>9}{'Cd std':>9}{'Cl':>9}{'exp Cd':>9}")
    for ang, r in summary.items():
        print(f"{ang:>6}{r['state']!s:>12}{r.get('cells')!s:>10}{r.get('iterations')!s:>7}"
              f"{r.get('Cd')!s:>9}{r.get('Cd_std_last50')!s:>9}{r.get('Cl')!s:>9}"
              f"{r.get('experiment_Cd')!s:>9}")


if __name__ == "__main__":
    asyncio.run(main())
