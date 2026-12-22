"""Job script of the truss sizing product: copied into the case and run on the cluster with the
Python of the CalculiX environment (numpy, scipy). Standalone: no simkivo imports.

  python truss_job.py optimize problem.json design.json truss.inp
      minimum weight under the stress and displacement limits (SLSQP from several seeded starts,
      exact stiffness method of a pin-jointed truss), and the CalculiX input of that design
  python truss_job.py check problem.json design.json truss.dat results.json
      the result from CalculiX's displacements: weight, largest displacement, axial stresses
      (from the displacements: CalculiX prints the stress of an inclined bar in global axes)
      and how far CalculiX and the optimizer's own model differ

Units are the problem's own (here in, kips, ksi, lb/in^3).
"""

from __future__ import annotations

import json
import sys

import numpy as np


def _geometry(pr: dict):
    nodes = np.array(pr["nodes"], float)
    bars = [(i, j) for i, j in pr["bars"]]
    group = np.array(pr["group"], int)
    length = np.array([np.linalg.norm(nodes[j] - nodes[i]) for i, j in bars])
    cosines = np.array([(nodes[j] - nodes[i]) / length[k] for k, (i, j) in enumerate(bars)])
    return nodes, bars, group, length, cosines


def free_dofs(pr: dict) -> list[int]:
    fixed = {3 * int(n) + d for n, dofs in pr["supports"].items() for d in dofs}
    return [d for d in range(3 * len(pr["nodes"])) if d not in fixed]


def solve(pr: dict, areas_g: np.ndarray) -> list[tuple[np.ndarray, np.ndarray]]:
    """(displacements, axial stresses) per load case, for the group areas."""
    nodes, bars, group, length, c = _geometry(pr)
    a = areas_g[group]
    n = 3 * len(nodes)
    k = np.zeros((n, n))
    for e, (i, j) in enumerate(bars):
        ke = pr["E"] * a[e] / length[e] * np.outer(c[e], c[e])
        d = [3 * i, 3 * i + 1, 3 * i + 2, 3 * j, 3 * j + 1, 3 * j + 2]
        k[np.ix_(d, d)] += np.block([[ke, -ke], [-ke, ke]])
    free = free_dofs(pr)
    out = []
    for case in pr["loads"]:
        f = np.zeros(n)
        for node, v in case.items():
            f[3 * int(node):3 * int(node) + 3] = v
        u = np.zeros(n)
        u[free] = np.linalg.solve(k[np.ix_(free, free)], f[free])
        out.append((u, stresses(pr, u)))
    return out


def stresses(pr: dict, u: np.ndarray) -> np.ndarray:
    _, bars, _, length, c = _geometry(pr)
    return np.array([pr["E"] / length[e] * c[e] @ (u[3 * j:3 * j + 3] - u[3 * i:3 * i + 3])
                     for e, (i, j) in enumerate(bars)])


def weight(pr: dict, areas_g: np.ndarray) -> float:
    _, _, group, length, _ = _geometry(pr)
    return pr["rho"] * float(areas_g[group] @ length)


def limits(pr: dict) -> tuple[np.ndarray, np.ndarray]:
    """Allowed tension and compression per member (positive numbers)."""
    group = np.array(pr["group"], int)
    return np.array(pr["stress_tension"])[group], np.array(pr["stress_compression"])[group]


def margins(pr: dict, areas_g: np.ndarray) -> np.ndarray:
    """>= 0 where every limit holds (scaled by the limit)."""
    ten, comp = limits(pr)
    free = free_dofs(pr)
    out = []
    for u, s in solve(pr, areas_g):
        out.append(1 - np.where(s >= 0, s / ten, -s / comp))
        out.append(1 - np.abs(u[free]) / pr["displacement_limit"])
    return np.concatenate(out)


def optimize(pr: dict) -> dict:
    from scipy.optimize import minimize

    ng = int(max(pr["group"])) + 1
    lo, hi = pr["min_area"], pr["max_area"]
    rng = np.random.default_rng(pr.get("seed", 0))
    best, runs = None, []
    for _ in range(pr.get("starts", 30)):
        r = minimize(lambda a: weight(pr, a), rng.uniform(lo, hi / 3, ng), method="SLSQP",
                     bounds=[(lo, hi)] * ng, constraints=[{"type": "ineq", "fun": lambda a: margins(pr, a)}],
                     options={"maxiter": 500, "ftol": 1e-12})
        feasible = bool(margins(pr, r.x).min() > -1e-5)
        runs.append({"weight": float(r.fun), "feasible": feasible, "success": bool(r.success)})
        if feasible and (best is None or r.fun < best[0]):
            best = (float(r.fun), r.x)
    if best is None:
        return {"feasible": False, "starts": runs}
    # how many starts reached the best weight: a sign that it is the global minimum
    agree = sum(s["feasible"] and abs(s["weight"] - best[0]) <= 1e-4 * best[0] for s in runs)
    return {"feasible": True, "weight": best[0], "areas": [float(v) for v in best[1]],
            "starts": len(runs), "starts_at_best": agree}


def write_ccx(pr: dict, areas_g: np.ndarray, path: str) -> None:
    nodes, bars, group, _, _ = _geometry(pr)
    lines = ["** written by simkivo truss_job.py", "*NODE, NSET=NALL"]
    lines += [f"{i + 1}, {x:.10g}, {y:.10g}, {z:.10g}" for i, (x, y, z) in enumerate(nodes)]
    lines.append("*ELEMENT, TYPE=T3D2, ELSET=EALL")
    lines += [f"{e + 1}, {i + 1}, {j + 1}" for e, (i, j) in enumerate(bars)]
    lines += ["*MATERIAL, NAME=MAT", "*ELASTIC", f"{pr['E']:.10g}, 0.3"]
    for e in range(len(bars)):
        lines += [f"*ELSET, ELSET=M{e + 1}", str(e + 1),
                  f"*SOLID SECTION, ELSET=M{e + 1}, MATERIAL=MAT", f"{areas_g[group[e]]:.10g}"]
    lines.append("*BOUNDARY")
    lines += [f"{int(n) + 1}, {d + 1}, {d + 1}" for n, dofs in pr["supports"].items() for d in dofs]
    for case in pr["loads"]:
        lines += ["*STEP", "*STATIC", "*CLOAD, OP=NEW"]
        lines += [f"{int(n) + 1}, {d + 1}, {v:.10g}" for n, vec in case.items() for d, v in enumerate(vec) if v]
        lines += ["*NODE PRINT, NSET=NALL", "U", "*END STEP"]
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


def read_ccx_displacements(path: str, n_nodes: int) -> list[np.ndarray]:
    """Displacement vectors (one per step) from CalculiX's .dat file."""
    steps: list[np.ndarray] = []
    cur = None
    with open(path) as f:
        for line in f:
            if line.strip().startswith("displacements"):
                cur = np.zeros(3 * n_nodes)
                steps.append(cur)
                continue
            parts = line.split()
            if cur is not None and len(parts) == 4:
                try:
                    node = int(parts[0]) - 1
                    cur[3 * node:3 * node + 3] = [float(x) for x in parts[1:]]
                except ValueError:
                    cur = None
            elif cur is not None and parts and not parts[0].lstrip("-").replace(".", "").isdigit():
                cur = None
    return steps


def check(pr: dict, design: dict, dat: str) -> dict:
    if not design.get("feasible"):
        return {"optimizer_feasible": "no"}
    a = np.array(design["areas"])
    ccx = read_ccx_displacements(dat, len(pr["nodes"]))
    if len(ccx) != len(pr["loads"]):
        return {"optimizer_feasible": "yes", "ccx_steps": len(ccx)}
    own = solve(pr, a)
    free = free_dofs(pr)
    ten, comp = limits(pr)
    dmax = max(float(np.abs(u[free]).max()) for u in ccx)
    ratio = max(float(np.max(np.where(s >= 0, s / ten, -s / comp))) for s in (stresses(pr, u) for u in ccx))
    smax = max(float(np.abs(stresses(pr, u)).max()) for u in ccx)
    own_dmax = max(float(np.abs(u[free]).max()) for u, _ in own)
    return {
        "weight": weight(pr, a), "max_displacement": dmax, "max_stress": smax,
        "max_stress_ratio": ratio, "displacement_limit": pr["displacement_limit"],
        # CalculiX against the optimizer's own stiffness model (should be ~0)
        "solver_check_diff_pct": abs(dmax - own_dmax) / own_dmax * 100,
        "optimizer_feasible": "yes", "starts_at_best": design["starts_at_best"],
        "areas": design["areas"],
    }


def _load(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def _save(obj: dict, path: str) -> None:
    with open(path, "w") as f:
        json.dump(obj, f, indent=2)


def main(argv: list[str]) -> None:
    cmd, problem = argv[0], _load(argv[1])
    if cmd == "optimize":
        design = optimize(problem)
        _save(design, argv[2])
        if design["feasible"]:
            write_ccx(problem, np.array(design["areas"]), argv[3])
        else:
            print("[truss] no feasible design inside the area bounds", file=sys.stderr)
    elif cmd == "check":
        _save(check(problem, _load(argv[2]), argv[3]), argv[4])
    else:
        raise SystemExit(f"unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv[1:])
