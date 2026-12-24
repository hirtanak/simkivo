"""Bench product: transonic airfoil drag minimisation, AIAA ADODG Case 2 (SU2, discrete adjoint).

RAE 2822 in viscous transonic flow (M 0.734, Re 6.5e6, Spalart-Allmaras) at fixed lift CL 0.824:
minimise the drag with the pitching moment CM >= -0.092 (about the quarter chord, nose-up
positive; the RAE 2822 starts outside it) and the area at least the original. One run = one
optimisation: SU2's shape_optimization.py (SLSQP) moves 38 Hicks-Henne bumps on the optimisation
mesh (level 2 of airfoil_mesh, 34 k points); the best feasible design and the original are then
solved again on a finer mesh made around each shape (level 3, 68 k points). The result is judged
by the drag ratio optimum / original on the same mesh (published optimisations: about 0.61-0.62,
from 192-204 to 119-125 counts), which cancels most of the discretisation error (6 % in the drag
itself on level 3; LLM_BENCH_LARGE §10g).

The airfoil and the SU2 settings come from SU2's tutorial "Turbulent 2D Constrained RAE2822"
(LGPL-2.1), downloaded when the case is built and checked by SHA-256; the meshes are our own.
SU2 reports the moment with the opposite sign (MOMENT_Z = -CM).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path

import numpy as np
from pydantic import BaseModel, Field

from . import airfoil_mesh

TUTORIAL = "https://raw.githubusercontent.com/su2code/Tutorials/master/design/Turbulent_2D_Constrained_RAE2822/"
CONSTRAINT_WEIGHT = 0.01
BUMP_BOUND = 0.01  # chords: the largest Hicks-Henne amplitude
SOURCES = {"mesh_RAE2822_turb.su2": "60fc63b5cab8eb1aeb3a3fe661a0f0c6a210fadb907f031f02efdb054883f11f",
           "turb_SA_RAE2822.cfg": "1f637101ec83f1d3569235005277d25582eb89b25f716b234d797ecfbc3004b0"}


class AirfoilOptParams(BaseModel):
    moment_limit: float = Field(-0.092, ge=-0.3, le=0.1, description="smallest allowed pitching-moment "
                                "coefficient CM about the quarter chord (nose-up positive) [-]")
    area_ratio_min: float = Field(1.0, ge=0.5, le=1.5, description="smallest allowed airfoil area as a "
                                  "fraction of the original RAE 2822 area [-]")
    target_cl: float = Field(0.824, ge=0.1, le=1.2, description="lift coefficient held during the optimisation [-]")
    mach: float = Field(0.734, ge=0.3, le=0.85, description="free-stream Mach number [-]")
    reynolds: float = Field(6.5e6, ge=1e5, le=1e8, description="Reynolds number on the chord [-]")
    design_iterations: int = Field(30, ge=1, le=80, description="optimizer (SLSQP) iterations")


class AirfoilOptOptions(BaseModel):
    opt_level: int = Field(2, ge=0, le=3, title="Mesh level for the optimisation")
    verify_level: int = Field(3, ge=1, le=4, title="Mesh level for the check of the result")
    design_flow_iterations: int = Field(4000, ge=500, le=20000, title="Flow iterations per design")
    constraint_weight: float = Field(CONSTRAINT_WEIGHT, gt=0, le=10,
                                     title="Weight of the moment and area constraints in SLSQP")
    bump_bound: float = Field(BUMP_BOUND, gt=0, le=1e10,
                              title="Largest Hicks-Henne amplitude [chords] (SU2's tutorial: 1e10, unbounded)")
    cfl: float = Field(10.0, gt=0, le=100, title="CFL number")


def _cache() -> Path:
    return Path(os.environ.get("SIMKIVO_MODEL_CACHE", Path.home() / ".cache" / "simkivo-model"))


def tutorial_file(name: str) -> Path:
    """A file of SU2's tutorial, downloaded once and checked by SHA-256."""
    path = _cache() / "su2-rae2822" / name
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(TUTORIAL + name, timeout=120) as r:
            data = r.read()
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != SOURCES[name]:
        path.unlink()
        raise ValueError(f"{name}: SHA-256 {digest} does not match the pinned {SOURCES[name]}")
    return path


def _set(text: str, **keys) -> str:
    for k, v in keys.items():
        text, n = re.subn(rf"(?m)^{k}\s*=.*$", f"{k}= {v}", text)
        if not n:
            text += f"\n{k}= {v}"
    return text


def write_case(out: Path, p: AirfoilOptParams, o: AirfoilOptOptions) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    loop = airfoil_mesh.read_su2_wall(tutorial_file("mesh_RAE2822_turb.su2"))
    mesh = f"mesh_L{o.opt_level}.su2"
    info = airfoil_mesh.write_su2(airfoil_mesh.build(loop, level=o.opt_level), out / mesh)
    area0 = airfoil_mesh_area(airfoil_mesh.read_su2_wall(out / mesh))
    tutorial = "\n".join(ln for ln in tutorial_file("turb_SA_RAE2822.cfg").read_text().splitlines()
                         if ln.strip() and not ln.lstrip().startswith("%"))
    base = _set(tutorial, MACH_NUMBER=p.mach, REYNOLDS_NUMBER=p.reynolds, TARGET_CL=p.target_cl, AOA=2.7,
                CFL_NUMBER=o.cfl, MESH_FILENAME=mesh, OUTPUT_FILES="(RESTART, SURFACE_CSV)",
                HISTORY_OUTPUT="(ITER, RMS_RES, AERO_COEFF)", MATH_PROBLEM="DIRECT")
    (out / "base.cfg").write_text(base + "\n")
    moment_z_max = -p.moment_limit  # SU2: MOMENT_Z = -CM
    (out / "opt").mkdir(exist_ok=True)
    (out / "opt" / "opt.cfg").write_text(_set(
        base, FIXED_CL_MODE="YES", RESTART_SOL="YES", ITER=o.design_flow_iterations,
        CONV_FIELD="DRAG", OPT_ITERATIONS=p.design_iterations,
        # the tutorial's unbounded bumps (+-1e10) and constraint weight 0.001 never met the moment
        # limit; weight 1 overshot (drag 520+ counts, a crash). Bumps within +-0.01 chord and
        # weight 0.01 meet it with the drag down to 0.67 of the original (UM890, 2026-12-23)
        OPT_CONSTRAINT=f"( MOMENT_Z < {moment_z_max:.6f} ) * {o.constraint_weight:g}; "
                       f"( AIRFOIL_AREA > {area0 * p.area_ratio_min:.6f} ) * {o.constraint_weight:g}",
        OPT_BOUND_UPPER=f"{o.bump_bound:g}", OPT_BOUND_LOWER=f"{-o.bump_bound:g}") + "\n")
    (out / "opt" / mesh).write_bytes((out / mesh).read_bytes())
    job = {"opt_mesh": mesh, "verify_level": o.verify_level, "aoa_start": 2.7, "target_cl": p.target_cl,
           "cl_tolerance": 0.002, "moment_z_max": moment_z_max, "moment_tolerance": 0.0005,
           "area_min": area0 * p.area_ratio_min, "area_original": area0, "lift_slope_per_deg": 0.19,
           "iters_first": 8000, "iters_second": 6000}
    (out / "airfoil.json").write_text(json.dumps(job, indent=2))  # not job.json: the scheduler's
    here = Path(__file__).parent
    for f in ("airfoil_job.py", "airfoil_mesh.py"):
        (out / f).write_text((here / f).read_text())
    (out / "Allrun").write_text("""#!/bin/bash
# generated by simkivo-model: the original on the optimisation mesh, SU2's adjoint shape
# optimisation from there, then the best feasible design and the original on the finer mesh
set -eo pipefail
python airfoil_job.py baseline > log.baseline 2>&1
( cd opt && SU2_MPI_COMMAND="$SU2_HOME/bin/mpirun --oversubscribe -x PATH -x LD_LIBRARY_PATH -x PYTHONPATH -n %i %s" \\
    python "$SU2_HOME/bin/shape_optimization.py" -g DISCRETE_ADJOINT -f opt.cfg -n "${NP:-1}" > log.opt 2>&1 ) \\
  || echo "[airfoil] the optimizer stopped early (opt/log.opt); checking the designs so far" >&2
python airfoil_job.py verify > log.verify 2>&1
""")
    (out / "Allrun").chmod(0o755)
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "su2", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/su2/run_case.sh",
            "opt_mesh": info, "area_original": area0, "design_variables": 38}


def airfoil_mesh_area(loop: np.ndarray) -> float:
    x, y = loop[:, 0], loop[:, 1]
    return float(0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


RESULT = "results.json"


def kpis(results_text: str, p: AirfoilOptParams | None = None) -> dict:
    """KPIs from results.json; the moment in the usual convention (CM = -MOMENT_Z)."""
    if not results_text.strip():
        return {}
    r = json.loads(results_text)
    out = {"feasible": r.get("feasible", "no"), "optimizer_evaluations": r.get("optimizer_evaluations", 0)}
    if r.get("feasible") != "yes":
        return out
    b, o = r["baseline_verify"], r["optimum_verify"]
    return out | {
        "drag_ratio": r["drag_ratio"], "drag_counts": o["CD"] * 1e4, "baseline_drag_counts": b["CD"] * 1e4,
        "moment_coefficient": -o["CMz"], "baseline_moment_coefficient": -b["CMz"],
        "area_ratio": o["area"] / b["area"], "angle_of_attack_deg": o["aoa"],
        "opt_mesh_drag_ratio": r["best_opt_mesh"]["CD"] / r["baseline_opt_mesh"]["CD"],
        "moment_ok": r["moment_ok"],
    }
