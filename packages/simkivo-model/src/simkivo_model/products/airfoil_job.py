"""Job script of the airfoil shape optimisation product: copied into the case and run on the
cluster with the Python of the SU2 environment (numpy, scipy). Standalone apart from
airfoil_mesh.py, which is copied next to it.

  python airfoil_job.py baseline   the starting airfoil on the optimisation mesh: fixed angle of
                                   attack first, then fixed lift from that solution (fixed lift
                                   from scratch does not converge on the finer meshes)
  python airfoil_job.py verify     the best feasible design of the optimisation and the starting
                                   airfoil, both on the finer verification mesh made around each
                                   shape; drag at the target lift interpolated from two fixed
                                   angles of attack; writes results.json

Settings come from airfoil.json (written by the product; job.json is the scheduler's). SU2 runs with $SU2_HOME/bin/mpirun on NP
ranks.
"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import airfoil_mesh as am

JOB = json.loads((HERE / "airfoil.json").read_text())


def _rows(path: Path) -> list[list[str]]:
    with open(path) as f:
        return list(csv.reader(f))


def _save(obj: dict, path: Path) -> None:
    path.write_text(json.dumps(obj, indent=2, default=float))


def mpirun(exe: str, cfg: str, cwd: Path) -> None:
    home = os.environ["SU2_HOME"]
    cmd = [f"{home}/bin/mpirun", "--oversubscribe", "-x", "PATH", "-x", "LD_LIBRARY_PATH", "-x", "PYTHONPATH",
           "-np", os.environ.get("NP", "1"), f"{home}/bin/{exe}", cfg]
    with open(cwd / f"log.{Path(cfg).stem}", "w") as log:
        subprocess.run(cmd, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, check=True)


def config(template: str, out: Path, **keys) -> None:
    """The template config with keys replaced (or appended)."""
    text = template
    for k, v in keys.items():
        line = f"{k}= {v}"
        text, n = re.subn(rf"(?m)^{k}\s*=.*$", line.replace("\\", "\\\\"), text)
        if not n:
            text += f"\n{line}"
    out.write_text(text + "\n")


def last_coefficients(case: Path) -> dict[str, float]:
    rows = _rows(case / "history.csv")
    head = [c.strip().strip('"') for c in rows[0]]
    last = rows[-1]
    return {k: float(last[head.index(k)]) for k in ("CL", "CD", "CMz", "rms[Rho]", "Inner_Iter") if k in head}


def final_aoa(log: Path, default: float) -> float:
    found = re.findall(r"Previous AOA\s*\|\s*([-0-9.eE+]+)", log.read_text(errors="replace"))
    return float(found[-1]) if found else default


def solve_fixed_aoa(case: Path, mesh: str, aoa: float, iters: int, restart: bool) -> dict[str, float]:
    template = (HERE / "base.cfg").read_text()
    name = f"aoa_{aoa:.4f}".replace(".", "p")
    config(template, case / f"{name}.cfg", MESH_FILENAME=mesh, AOA=f"{aoa:.6f}", FIXED_CL_MODE="NO",
           RESTART_SOL="YES" if restart else "NO", ITER=iters)
    mpirun("SU2_CFD", f"{name}.cfg", case)
    shutil.copy(case / "restart_flow.dat", case / "solution_flow.dat")
    return {"aoa": aoa, **last_coefficients(case)}


def at_target_lift(case: Path, mesh: str, aoa0: float) -> dict:
    """Two fixed angles of attack around aoa0 (the second from the first's solution); the drag and
    moment at the target lift by linear interpolation in the lift."""
    a = solve_fixed_aoa(case, mesh, aoa0, JOB["iters_first"], restart=False)
    slope = JOB["lift_slope_per_deg"]
    aoa1 = aoa0 + (JOB["target_cl"] - a["CL"]) / slope  # aim at the target with the second point
    b = solve_fixed_aoa(case, mesh, aoa1, JOB["iters_second"], restart=True)
    t = (JOB["target_cl"] - a["CL"]) / (b["CL"] - a["CL"])
    return {"points": [a, b], "aoa": a["aoa"] + t * (b["aoa"] - a["aoa"]),
            "CD": a["CD"] + t * (b["CD"] - a["CD"]), "CMz": a["CMz"] + t * (b["CMz"] - a["CMz"])}


def area(loop: np.ndarray) -> float:
    x, y = loop[:, 0], loop[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def baseline() -> None:
    case = HERE / "baseline"
    case.mkdir(exist_ok=True)
    shutil.copy(HERE / JOB["opt_mesh"], case)
    template = (HERE / "base.cfg").read_text()
    config(template, case / "s1.cfg", MESH_FILENAME=JOB["opt_mesh"], AOA=JOB["aoa_start"],
           FIXED_CL_MODE="NO", RESTART_SOL="NO", ITER=JOB["iters_first"])
    mpirun("SU2_CFD", "s1.cfg", case)
    shutil.copy(case / "restart_flow.dat", case / "solution_flow.dat")
    config(template, case / "s2.cfg", MESH_FILENAME=JOB["opt_mesh"], AOA=JOB["aoa_start"],
           FIXED_CL_MODE="YES", RESTART_SOL="YES", ITER=JOB["iters_first"])
    mpirun("SU2_CFD", "s2.cfg", case)
    shutil.copy(case / "restart_flow.dat", HERE / "opt" / "solution_flow.dat")
    aoa = final_aoa(case / "log.s2", JOB["aoa_start"])
    opt = (HERE / "opt" / "opt.cfg").read_text()
    (HERE / "opt" / "opt.cfg").write_text(re.sub(r"(?m)^AOA\s*=.*$", f"AOA= {aoa:.6f}", opt))
    _save({"aoa": aoa, **last_coefficients(case)}, HERE / "baseline.json")


def best_design() -> tuple[int, dict] | tuple[None, None]:
    """The lowest-drag evaluation that meets the lift, moment and area limits (SU2's numbering)."""
    path = HERE / "opt" / "history_project.csv"
    if not path.exists():
        return None, None
    rows = _rows(path)
    head = [c.strip().strip('"') for c in rows[0]]
    best = None
    for r in rows[1:]:
        v = {h: float(x) for h, x in zip(head, r, strict=False) if x.strip()}
        ok = (abs(v["LIFT"] - JOB["target_cl"]) <= JOB["cl_tolerance"]
              and v["MOMENT_Z"] <= JOB["moment_z_max"] + JOB["moment_tolerance"]
              and v["AIRFOIL_AREA"] >= JOB["area_min"] * (1 - 1e-4))
        if ok and (best is None or v["DRAG"] < best[1]["DRAG"]):
            best = (int(v["EVALUATION"]), v)
    return best or (None, None)


def verify() -> None:
    out: dict = {"baseline_opt_mesh": json.loads((HERE / "baseline.json").read_text())}
    n, row = best_design()
    hist = HERE / "opt" / "history_project.csv"
    out["optimizer_evaluations"] = len(_rows(hist)) - 1 if hist.exists() else 0
    if n is None:
        out["feasible"] = "no"
        _save(out, HERE / "results.json")
        return
    dsn = HERE / "opt" / "DESIGNS" / f"DSN_{n:03d}"
    out["best_opt_mesh"] = {"evaluation": n, "CD": row["DRAG"], "CL": row["LIFT"], "CMz": row["MOMENT_Z"],
                            "area": row["AIRFOIL_AREA"]}
    shapes = {"baseline": am.read_su2_wall(HERE / JOB["opt_mesh"]),
              "optimum": am.read_su2_wall(next(dsn.glob("*_deform.su2")))}
    aoa_opt = final_aoa(dsn / "DIRECT" / "log_Direct.out", out["baseline_opt_mesh"]["aoa"])
    for name, loop in shapes.items():
        case = HERE / f"verify_{name}"
        case.mkdir(exist_ok=True)
        info = am.write_su2(am.build(loop, level=JOB["verify_level"]), case / "verify.su2")
        res = at_target_lift(case, "verify.su2", out["baseline_opt_mesh"]["aoa"] if name == "baseline" else aoa_opt)
        out[f"{name}_verify"] = {**res, "area": area(loop), "mesh": info}
    b, o = out["baseline_verify"], out["optimum_verify"]
    out.update(feasible="yes", drag_ratio=o["CD"] / b["CD"],
               moment_ok="yes" if o["CMz"] <= JOB["moment_z_max"] + JOB["moment_tolerance"] else "no")
    _save(out, HERE / "results.json")


def drag_spread(case: Path, last: int = 1000) -> float | None:
    """Range of the drag over the last iterations of the latest solution in the case [counts]."""
    rows = _rows(case / "history.csv")
    head = [c.strip().strip('"') for c in rows[0]]
    if "CD" not in head or len(rows) < 3:
        return None
    cd = [float(r[head.index("CD")]) for r in rows[1:][-last:]]
    return (max(cd) - min(cd)) * 1e4


def flow() -> None:
    """One flow solution (product airfoil_flow) with the lift handled as JOB["flow"]["lift_mode"]
    says: fixed_lift (from scratch), fixed_aoa, fixed_aoa_then_lift, or two_aoa (interpolated)."""
    f = JOB["flow"]
    case = HERE / "flow"
    case.mkdir(exist_ok=True)
    shutil.copy(HERE / f["mesh"], case)
    template = (HERE / "base.cfg").read_text()
    mode, aoa = f["lift_mode"], f["aoa"]
    out: dict = {"lift_mode": mode}
    try:
        if mode == "two_aoa":
            res = at_target_lift(case, f["mesh"], aoa)
            last = res["points"][-1]
            out.update(CL=JOB["target_cl"], CD=res["CD"], CMz=res["CMz"], aoa=res["aoa"],
                       rms_rho=max(p["rms[Rho]"] for p in res["points"]),
                       iterations=sum(p["Inner_Iter"] + 1 for p in res["points"]), points=res["points"],
                       last_point=last)
        else:
            stages = {"fixed_lift": [("YES", "NO")], "fixed_aoa": [("NO", "NO")],
                      "fixed_aoa_then_lift": [("NO", "NO"), ("YES", "YES")]}[mode]
            total = 0
            for k, (fixed_cl, restart) in enumerate(stages):
                config(template, case / f"stage{k + 1}.cfg", MESH_FILENAME=f["mesh"], AOA=f"{aoa:.6f}",
                       FIXED_CL_MODE=fixed_cl, RESTART_SOL=restart, ITER=f["iterations"])
                mpirun("SU2_CFD", f"stage{k + 1}.cfg", case)
                shutil.copy(case / "restart_flow.dat", case / "solution_flow.dat")
                c = last_coefficients(case)
                total += int(c.get("Inner_Iter", 0)) + 1
            out.update(CL=c["CL"], CD=c["CD"], CMz=c["CMz"], rms_rho=c["rms[Rho]"], iterations=total,
                       aoa=final_aoa(case / f"log.stage{len(stages)}", aoa) if stages[-1][0] == "YES" else aoa)
        # converged: the lift where it should be and the drag settled; in fixed-lift mode the
        # residual levels off and wobbles (-5 to -5.7 on level 2), so it only has to be low
        lift_ok = mode == "fixed_aoa" or abs(out["CL"] - JOB["target_cl"]) <= JOB["cl_tolerance"]
        out["drag_spread_counts"] = drag_spread(case)
        settled = out["drag_spread_counts"] is not None and out["drag_spread_counts"] <= f["drag_spread_max"]
        out["converged"] = "yes" if lift_ok and settled and out["rms_rho"] < f["residual_converged"] else "no"
    except subprocess.CalledProcessError as e:
        out.update(converged="no", error=f"SU2 stopped ({e.returncode}); see the logs in flow/")
    _save(out, HERE / "results.json")


if __name__ == "__main__":
    {"baseline": baseline, "verify": verify, "flow": flow}[sys.argv[1]]()
