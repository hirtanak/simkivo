"""One scoring of trajectory models (crash-type transients), shared by the AutoSim export, the
GP / POD+GP baselines and imported programs.

Self-contained on purpose: only numpy, no simkivo import. The AutoSim export copies this file
unchanged into the bundle as the problem's custom metrics (AutoSim loads them in its own Python),
and records its sha256, so what the agent is ranked by is what Simkivo scores with.

Scored frames: the forecast only (the input window is left out). Per design: the relative errors
of the peak force, the max crush and the final internal energy, and the force RMSE. A set of
designs (all, or one group) passes when the mean peak and crush errors and the worst crush error
are within the gates and the mean energy error is within its consistency check; the force RMSE
ranks the ones that pass. Groups with fewer than MIN_GROUP designs are not judged.
"""

from __future__ import annotations

import numpy as np

# field indices of the trajectory arrays [time, field]; the export appends a configure() call
ROLES = {"crush": 0, "force": 2, "energy": 3}
GATES = {"peak": 0.05, "crush": 0.05, "crush_worst": 0.15, "energy": 0.01}
MIN_GROUP = 3
# fixed names (design memo 15.3) and the AutoSim metric names they are reported under
NAMES = {"force_rmse_kN": "valForceRmse", "peak_force_rel": "valPeakForceErr",
         "max_crush_rel": "valMaxCrushErr", "final_energy_rel": "valFinalEnergyErr"}
WORST = "valMaxCrushWorst"  # max_crush_rel aggregated by max


def configure(crush: int, force: int, energy: int, gates: dict | None = None) -> None:
    ROLES.update(crush=crush, force=force, energy=energy)
    GATES.update(gates or {})


def _rel(a: float, b: float) -> float:
    return float(abs(a - b) / max(abs(b), 1e-9))


def kpis(traj: np.ndarray) -> tuple[float, float, float]:
    """(peak force, max crush, final energy) of one trajectory [time, field]."""
    return (float(np.max(traj[:, ROLES["force"]])), float(np.max(traj[:, ROLES["crush"]])),
            float(traj[-1, ROLES["energy"]]))


def per_design(truth: np.ndarray, pred: np.ndarray | None = None, kpi: tuple | None = None,
               force: np.ndarray | None = None) -> dict[str, float]:
    """Errors of one design. truth: [forecast frames, field]; pred: a predicted trajectory of the
    same shape, or kpi (peak, crush, energy) and/or force [forecast frames] from separate models."""
    if pred is not None:
        kpi, force = kpis(pred), pred[:, ROLES["force"]]
    tp, tc, te = kpis(truth)
    r: dict[str, float] = {}
    if kpi is not None:
        r["peak_force_rel"] = _rel(kpi[0], tp)
        r["max_crush_rel"] = _rel(kpi[1], tc)
        r["final_energy_rel"] = _rel(kpi[2], te)
    if force is not None:
        r["force_rmse_kN"] = float(np.sqrt(np.mean((np.asarray(force) - truth[:, ROLES["force"]]) ** 2)))
    return r


def summarize(rows: list[dict[str, float]]) -> dict:
    """Mean of every error, the worst crush error, and the verdict of a set of designs."""
    out: dict = {"n": len(rows)}
    for k in ("force_rmse_kN", "peak_force_rel", "max_crush_rel", "final_energy_rel"):
        vals = [r[k] for r in rows if k in r]
        out[k] = float(np.mean(vals)) if vals else None
    crush = [r["max_crush_rel"] for r in rows if "max_crush_rel" in r]
    out["max_crush_worst"] = float(max(crush)) if crush else None
    out["verdict"] = verdict(out)
    return out


def verdict(s: dict) -> str:
    """pass | fail | insufficient (too few designs) | n/a (no KPI errors)."""
    if s["n"] < MIN_GROUP:
        return "insufficient"
    if s["peak_force_rel"] is None or s["max_crush_rel"] is None:
        return "n/a"
    ok = (s["peak_force_rel"] <= GATES["peak"] and s["max_crush_rel"] <= GATES["crush"]
          and s["max_crush_worst"] <= GATES["crush_worst"] and s["final_energy_rel"] <= GATES["energy"])
    return "pass" if ok else "fail"


def score(rows: list[dict[str, float]], groups: list[str]) -> dict:
    """{"all": summary, group: summary, ...} for per-design rows and their group labels."""
    out = {"all": summarize(rows)}
    for g in sorted(set(groups)):
        out[g] = summarize([r for r, h in zip(rows, groups, strict=True) if h == g])
    return out


def penalty(peak: float, crush: float, worst: float, energy: float) -> float:
    """How far a model is outside the gates (0 inside)."""
    return (10 * max(0.0, peak - GATES["peak"]) / GATES["peak"]
            + 10 * max(0.0, crush - GATES["crush"]) / GATES["crush"]
            + 10 * max(0.0, worst - GATES["crush_worst"]) / GATES["crush_worst"]
            + 10 * max(0.0, energy - GATES["energy"]) / GATES["energy"])


# --- AutoSim custom metrics: f(pred, truth, sample, profile) per trajectory, and the objective ---

def force_rmse(pred, truth, sample=None, profile=None) -> float:
    return per_design(truth, pred)["force_rmse_kN"]


def peak_force_err(pred, truth, sample=None, profile=None) -> float:
    return per_design(truth, pred)["peak_force_rel"]


def max_crush_err(pred, truth, sample=None, profile=None) -> float:
    return per_design(truth, pred)["max_crush_rel"]


def final_energy_err(pred, truth, sample=None, profile=None) -> float:
    return per_design(truth, pred)["final_energy_rel"]


def objective(values: dict):
    """Gate on peak / crush / worst crush / energy, then rank by force RMSE (memo 15.3, 15.13)."""
    v = [values.get(k) for k in (NAMES["force_rmse_kN"], NAMES["peak_force_rel"],
                                 NAMES["max_crush_rel"], WORST, NAMES["final_energy_rel"])]
    if None in v:
        return None, "undefined"
    r, p, c, w, e = v
    return r * (1 + penalty(p, c, w, e)), ("force RMSE x (1 + penalties for mean peak, mean crush, "
                                           "worst crush and mean energy errors beyond the gates)")
