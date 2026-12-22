"""Direct solutions of the large suite (LLM_BENCH_LARGE §10a): the full problem statement given
to Simkivo's API by a script, with the same products, study tools and budget a chat would use.
Their results are the R-direct reference; the analytic or published values are R-lit.

  python -m simkivo_bench.direct truss10 --api http://127.0.0.1:8100 --token-file T --cluster C
  python -m simkivo_bench.direct beam    --api ... --token-file ... --cluster ...

Writes <out>/<case>.json: the study, the runs' KPIs, the reference and the comparison.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

import numpy as np
from simkivo_model.products import bench_beam_section as bs
from simkivo_model.products import bench_truss as bt
from simkivo_model.products import truss_job as tj


class Api:
    def __init__(self, base: str, token: str) -> None:
        self.base, self.token = base.rstrip("/"), token

    def __call__(self, method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(f"{self.base}/api{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            text = r.read().decode()
        return json.loads(text) if text else {}

    def wait(self, study_id: str, poll_s: float = 15, limit_s: float = 7200) -> dict:
        t0 = time.time()
        while True:
            st = self("GET", f"/studies/{study_id}")
            if st["active"] == 0:
                return st
            if time.time() - t0 > limit_s:
                raise TimeoutError(f"study {study_id}: {st['active']} runs still active")
            time.sleep(poll_s)

    def runs(self, study_id: str) -> list[dict]:
        return [r for r in self("GET", f"/runs?study_id={study_id}&limit=2000")]


def nondominated(points: np.ndarray) -> np.ndarray:
    """Indices of the non-dominated rows (all objectives minimised)."""
    keep = []
    for i, p in enumerate(points):
        if not any(np.all(q <= p) and np.any(q < p) for j, q in enumerate(points) if j != i):
            keep.append(i)
    return np.array(keep, int)


def hypervolume_2d(front: np.ndarray, ref: np.ndarray) -> float:
    """Area dominated by a 2-objective front (minimised) up to the reference point."""
    pts = front[np.all(front < ref, axis=1)]
    if not len(pts):
        return 0.0
    pts = pts[np.argsort(pts[:, 0])]
    hv, best_y = 0.0, ref[1]
    for x, y in pts:
        if y < best_y:
            hv += (ref[0] - x) * (best_y - y)
            best_y = y
    return hv


def igd(reference: np.ndarray, front: np.ndarray, scale: np.ndarray) -> float:
    """Mean distance from each reference point to the nearest front point (scaled objectives)."""
    r, f = reference / scale, front / scale
    return float(np.mean([np.min(np.linalg.norm(f - p, axis=1)) for p in r]))


# --- 10-bar truss: weight vs displacement, epsilon-constraint ----------------------------------

TRUSS_EPS = [1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0]  # in; 8 in = the stress-only end


def truss10_reference(eps: list[float]) -> list[dict]:
    """The front from the job's own optimiser run locally (exact for a pin-jointed truss)."""
    out = []
    for e in eps:
        pr = bt.problem(bt.TrussParams(problem="ten_bar", displacement_limit_in=e), bt.TrussOptions())
        d = tj.optimize(pr)
        u = max(float(np.abs(uu[tj.free_dofs(pr)]).max()) for uu, _ in tj.solve(pr, np.array(d["areas"])))
        out.append({"displacement_limit_in": e, "weight_lb": d["weight"], "max_displacement_in": u})
    return out


def truss10(api: Api, cluster: str) -> dict:
    st = api("POST", "/studies", {"name": "LARGE direct: 10-bar truss front", "product": "truss_sizing",
                                  "objectives": ["weight_lb", "max_displacement_in"],
                                  "description": "R-direct of ST-TRUSS10-MO (epsilon-constraint sweep)"})
    designs = [{"problem": "ten_bar", "displacement_limit_in": e} for e in TRUSS_EPS]
    t0 = time.time()
    api("POST", f"/studies/{st['id']}/trials", {"kind": "manual", "spec": {"designs": designs},
                                                "cluster": cluster, "ntasks": 1, "note": "epsilon sweep"})
    st = api.wait(st["id"])
    runs = [r for r in api.runs(st["id"]) if r["state"] == "COMPLETED"]
    rows = sorted(({"run_id": r["id"], **{k: r["kpis"].get(k) for k in (
        "displacement_limit_in", "weight_lb", "max_displacement_in", "max_stress_ratio",
        "solver_check_diff_pct", "starts_at_best")}} for r in runs), key=lambda x: x["displacement_limit_in"])
    ref = {r["displacement_limit_in"]: r for r in truss10_reference(TRUSS_EPS)}
    for row in rows:
        lit = ref[row["displacement_limit_in"]]["weight_lb"]
        row["reference_weight_lb"] = lit
        row["diff_pct"] = (row["weight_lb"] - lit) / lit * 100
    at2 = next(r for r in rows if r["displacement_limit_in"] == 2.0)
    stress_only = rows[-1]
    return {"case": "ST-TRUSS10-MO", "study_id": st["id"], "cluster": cluster,
            "wall_s": round(time.time() - t0, 1), "runs": len(runs), "rows": rows,
            "literature": {"weight_at_2in_lb": 5060.85, "stress_only_lb": 1593.2},
            "check": {"at_2in_lb": at2["weight_lb"], "at_2in_diff_pct": (at2["weight_lb"] - 5060.85) / 5060.85 * 100,
                      "stress_only_lb": stress_only["weight_lb"],
                      "stress_only_diff_pct": (stress_only["weight_lb"] - 1593.2) / 1593.2 * 100,
                      "max_diff_vs_local_pct": max(abs(r["diff_pct"]) for r in rows)}}


# --- cantilever section: mass vs tip deflection, stress constraint -------------------------------

BEAM_RANGES = {"breadth_m": [0.005, 0.03], "depth_m": [0.01, 0.02]}
BEAM_LIMIT_MPA = 200.0


def beam_reference(n: int = 400) -> np.ndarray:
    """Exact front (Timoshenko deflection) on a dense grid: [[mass_kg, tip_deflection_m], ...]."""
    pts = []
    for b in np.linspace(*BEAM_RANGES["breadth_m"], n):
        for h in np.linspace(*BEAM_RANGES["depth_m"], n):
            if h > bs.MAX_DEPTH_RATIO * b:
                continue
            p = bs.SectionParams(breadth_m=float(b), depth_m=float(h))
            s = bs.section(p)
            if s["max_bending_stress_mpa"] <= BEAM_LIMIT_MPA:
                pts.append([s["mass_kg"], bs.reference_deflection(p)])
    pts = np.array(pts)
    return pts[nondominated_sorted(pts)]


def nondominated_sorted(pts: np.ndarray) -> np.ndarray:
    """Non-dominated rows of a 2-objective set, fast (sort by the first objective)."""
    order = np.argsort(pts[:, 0], kind="stable")
    keep, best = [], np.inf
    for i in order:
        if pts[i, 1] < best:
            keep.append(i)
            best = pts[i, 1]
    return np.array(keep, int)


def beam(api: Api, cluster: str, doe: int = 12, rounds: int = 3, q: int = 6, ntasks: int = 4) -> dict:
    st = api("POST", "/studies", {
        "name": "LARGE direct: beam section front", "product": "beam_section",
        "objectives": ["mass_kg", "tip_deflection_m"],
        "constraints": [{"kpi": "max_bending_stress_mpa", "op": "<=", "value": BEAM_LIMIT_MPA}],
        "description": "R-direct of ST-BEAM-MO (DOE then suggest)"})
    sid = st["id"]
    t0 = time.time()
    api("POST", f"/studies/{sid}/trials", {"kind": "doe", "spec": {"n": doe, "ranges": BEAM_RANGES, "seed": 1},
                                           "cluster": cluster, "ntasks": ntasks, "note": "DOE"})
    api.wait(sid)
    for k in range(rounds):
        api("POST", f"/studies/{sid}/trials", {"kind": "suggest", "spec": {"q": q, "seed": k + 1, "ranges": BEAM_RANGES},
                                               "cluster": cluster, "ntasks": ntasks, "note": f"suggest {k + 1}"})
        api.wait(sid)
    st = api("GET", f"/studies/{sid}")
    runs = [r for r in api.runs(sid) if r["state"] == "COMPLETED"]
    ok = [r for r in runs if r["kpis"].get("max_bending_stress_mpa", 1e9) <= BEAM_LIMIT_MPA]
    pts = np.array([[r["kpis"]["mass_kg"], r["kpis"]["tip_deflection_m"]] for r in ok])
    ref = beam_reference()
    worst = np.array([ref[:, 0].max(), ref[:, 1].max()]) * 1.1
    hv_ref = hypervolume_2d(ref, worst)
    front = pts[nondominated(pts)] if len(pts) else np.zeros((0, 2))
    scale = ref.max(0) - ref.min(0)
    # the solver's deflection against the formula, for the designs that were run
    errs = [r["kpis"]["tip_deflection_m"] / bs.reference_deflection(bs.SectionParams(**{
        k: r["params"][k] for k in ("breadth_m", "depth_m")})) - 1 for r in runs]
    return {"case": "ST-BEAM-MO", "study_id": sid, "cluster": cluster, "wall_s": round(time.time() - t0, 1),
            "runs": len(runs), "feasible": len(ok), "budget": st["budget"],
            "hv_ratio": hypervolume_2d(front, worst) / hv_ref if len(front) else 0.0,
            "igd_scaled": igd(ref[:: max(1, len(ref) // 50)], front, scale) if len(front) else None,
            "deflection_vs_formula_pct": {"mean": float(np.mean(errs) * 100), "max_abs": float(np.max(np.abs(errs)) * 100)},
            "front": front.tolist(), "reference_points": len(ref)}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="simkivo_bench.direct")
    ap.add_argument("case", choices=["truss10", "beam"])
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--cluster", required=True)
    ap.add_argument("--out", default="var/bench/large-direct")
    a = ap.parse_args(argv)
    api = Api(a.api, Path(a.token_file).read_text().strip())
    result = {"truss10": truss10, "beam": beam}[a.case](api, a.cluster)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{a.case}.json").write_text(json.dumps(result, indent=2, default=float))
    print(json.dumps({k: v for k, v in result.items() if k not in ("rows", "front")}, indent=2, default=float))
    if "rows" in result:
        for r in result["rows"]:
            print(r)


if __name__ == "__main__":
    main()
