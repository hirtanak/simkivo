"""Bench product: minimum-weight sizing of a classic truss benchmark (CalculiX).

One run = one optimisation: given the displacement limit (and optionally the stress limit, the
load and the area bounds), the job finds the lightest member areas (truss_job.py, SLSQP from
seeded starts on the exact stiffness of a pin-jointed truss) and solves that design with CalculiX
(T3D2 truss elements); the KPIs come from CalculiX's displacements. A study that varies the
displacement limit traces the weight-displacement trade-off (epsilon-constraint method).

Problems (data as published; units in, kips, ksi, lb):
- ten_bar: planar 10-bar truss, two 360 in bays, 100 kips down at the two free lower nodes,
  E 1e4 ksi, 0.1 lb/in^3, stress +-25 ksi, areas 0.1-35 in^2 (Venkayya 1971; Haftka & Gurdal
  1992). Displacement limit 2 in: 5060.85 lb; stress limit only: 1593.2 lb.
- twenty_five_bar: 25-bar space truss in 8 symmetric groups, two load cases, tension 40 ksi,
  compression limits per group, displacement +-0.35 in, areas 0.01-5 in^2 (Schmit & Farshi 1974
  and later). 545.16 lb with 0.5 kips on node 6 in load case 1 (545.38 lb with 0.6 kips).
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field


class TrussProblem(str, Enum):
    ten_bar = "ten_bar"
    twenty_five_bar = "twenty_five_bar"


class TrussParams(BaseModel):
    problem: TrussProblem = Field(TrussProblem.ten_bar, description="benchmark truss: 'ten_bar' "
                                  "(planar, 10 members) or 'twenty_five_bar' (space, 8 member groups)")
    displacement_limit_in: float = Field(2.0, gt=0, le=50,
                                         description="largest allowed nodal displacement in any direction [in]")
    stress_limit_ksi: float | None = Field(None, gt=0, le=200, description="allowed axial stress in "
                                           "tension and compression [ksi]; empty = the benchmark's "
                                           "(10-bar 25 ksi; 25-bar 40 ksi tension, per-group compression)")
    load_kips: float | None = Field(None, gt=0, le=1000, description="10-bar: the downward load at each "
                                    "of the two loaded nodes [kips]; empty = 100")
    min_area_in2: float | None = Field(None, gt=0, le=10,
                                       description="smallest member area [in^2]; empty = 0.1 (10-bar), 0.01 (25-bar)")
    max_area_in2: float | None = Field(None, gt=0, le=100,
                                       description="largest member area [in^2]; empty = 35 (10-bar), 5 (25-bar)")


class TrussOptions(BaseModel):
    starts: int = Field(30, ge=1, le=200, title="Optimizer starts (seeded)")
    seed: int = Field(0, ge=0, title="Seed of the starting designs")
    node6_load_x_kips: float = Field(0.5, ge=0, le=10, title="25-bar: x load on node 6 in load case 1 [kips]")


def _ten_bar(p: TrussParams) -> dict:
    load = p.load_kips if p.load_kips is not None else 100.0
    s = p.stress_limit_ksi if p.stress_limit_ksi is not None else 25.0
    return {
        "name": "ten_bar",
        "nodes": [[720, 360, 0], [720, 0, 0], [360, 360, 0], [360, 0, 0], [0, 360, 0], [0, 0, 0]],
        "bars": [[2, 4], [0, 2], [3, 5], [1, 3], [2, 3], [0, 1], [3, 4], [2, 5], [1, 2], [0, 3]],
        "group": list(range(10)),
        # nodes 5 and 6 pinned; the truss stays in its plane
        "supports": {"4": [0, 1, 2], "5": [0, 1, 2], "0": [2], "1": [2], "2": [2], "3": [2]},
        "loads": [{"1": [0, -load, 0], "3": [0, -load, 0]}],
        "E": 1.0e4, "rho": 0.1,
        "stress_tension": [s] * 10, "stress_compression": [s] * 10,
        "min_area": p.min_area_in2 or 0.1, "max_area": p.max_area_in2 or 35.0,
    }


_GROUPS_25 = [[(1, 2)],
              [(1, 4), (2, 3), (1, 5), (2, 6)],
              [(2, 5), (2, 4), (1, 3), (1, 6)],
              [(3, 6), (4, 5)],
              [(3, 4), (5, 6)],
              [(3, 10), (6, 7), (4, 9), (5, 8)],
              [(3, 8), (4, 7), (6, 9), (5, 10)],
              [(3, 7), (4, 8), (5, 9), (6, 10)]]
_COMP_25 = [35.092, 11.590, 17.305, 35.092, 35.092, 6.759, 6.959, 11.082]


def _twenty_five_bar(p: TrussParams, o: TrussOptions) -> dict:
    bars, group = [], []
    for g, members in enumerate(_GROUPS_25):
        for i, j in members:
            bars.append([i - 1, j - 1])
            group.append(g)
    s = p.stress_limit_ksi
    return {
        "name": "twenty_five_bar",
        "nodes": [[-37.5, 0, 200], [37.5, 0, 200], [-37.5, 37.5, 100], [37.5, 37.5, 100],
                  [37.5, -37.5, 100], [-37.5, -37.5, 100], [-100, 100, 0], [100, 100, 0],
                  [100, -100, 0], [-100, -100, 0]],
        "bars": bars, "group": group,
        "supports": {str(n): [0, 1, 2] for n in range(6, 10)},
        "loads": [{"0": [1.0, 10.0, -5.0], "1": [0.0, 10.0, -5.0], "2": [0.5, 0, 0],
                   "5": [o.node6_load_x_kips, 0, 0]},
                  {"0": [0.0, 20.0, -5.0], "1": [0.0, -20.0, -5.0]}],
        "E": 1.0e4, "rho": 0.1,
        "stress_tension": [s or 40.0] * 8, "stress_compression": [s] * 8 if s else _COMP_25,
        "min_area": p.min_area_in2 or 0.01, "max_area": p.max_area_in2 or 5.0,
    }


def problem(p: TrussParams, o: TrussOptions) -> dict:
    pr = _ten_bar(p) if p.problem == TrussProblem.ten_bar else _twenty_five_bar(p, o)
    if pr["min_area"] >= pr["max_area"]:
        raise ValueError("min_area_in2 must be below max_area_in2")
    return pr | {"displacement_limit": p.displacement_limit_in, "starts": o.starts, "seed": o.seed}


def write_case(out: Path, p: TrussParams, o: TrussOptions) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    pr = problem(p, o)
    (out / "problem.json").write_text(json.dumps(pr, indent=1))
    (out / "truss_job.py").write_text((Path(__file__).parent / "truss_job.py").read_text())
    (out / "Allrun").write_text("""#!/bin/bash
# generated by simkivo-model: optimise the member areas, then solve that design with CalculiX
set -eo pipefail
python truss_job.py optimize problem.json design.json truss.inp > log.optimize 2>&1
ccx -i truss > log.ccx 2>&1
grep -q "Job finished" log.ccx || { echo "[truss] CalculiX did not finish (log.ccx)" >&2; exit 1; }
python truss_job.py check problem.json design.json truss.dat results.json
""")
    (out / "Allrun").chmod(0o755)
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "calculix", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/calculix/run_case.sh",
            "members": len(pr["bars"]), "design_variables": max(pr["group"]) + 1,
            "load_cases": len(pr["loads"])}


RESULT = "results.json"


def kpis(results_text: str) -> dict:
    """KPIs from results.json (truss_job.py check); booleans as "yes"/"no" for the chat tools."""
    if not results_text.strip():
        return {}
    r = json.loads(results_text)
    if r.get("optimizer_feasible") != "yes":
        return {"optimizer_feasible": "no"}
    if "weight" not in r:
        return {"optimizer_feasible": "yes"}
    return {"weight_lb": r["weight"], "max_displacement_in": r["max_displacement"],
            "max_stress_ksi": r["max_stress"], "max_stress_ratio": r["max_stress_ratio"],
            "displacement_limit_in": r["displacement_limit"],
            "solver_check_diff_pct": r["solver_check_diff_pct"],
            "starts_at_best": r["starts_at_best"], "optimizer_feasible": "yes",
            **{f"area_{i + 1}_in2": a for i, a in enumerate(r["areas"])}}
