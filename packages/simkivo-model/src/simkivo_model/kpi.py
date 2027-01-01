"""KPI extraction from solver outputs (pure functions on text/CSV, no solver needed)."""

from __future__ import annotations

import csv
import io
import re

import numpy as np

from .opencourant_deck import FIXED_WALL_ID, IMPACTOR_WALL_ID, RWALL_TH_TITLE

# /TH/RWALL DEF variables per wall (cumulative impulses): FNX FNY FNZ FTX FTY FTZ


def _moving_average(y: np.ndarray, n: int) -> np.ndarray:
    if n <= 1 or len(y) < n:
        return y
    k = np.ones(n) / n
    return np.convolve(y, k, mode="same")


def _th_table(th_csv: str) -> tuple[list[str], np.ndarray]:
    """Header and samples of a T01 CSV. Left out: incomplete or non-finite rows (a killed run can end
    in the middle of one) and rows whose time does not increase (written again after a restart)."""
    rows = list(csv.reader(io.StringIO(th_csv)))
    head = [h.strip() for h in rows[0]] if rows else []
    data = []
    for r in rows[1:]:
        try:
            x = [float(v) for v in r]
        except ValueError:
            continue
        if len(x) == len(head) and np.all(np.isfinite(x)) and (not data or x[0] > data[-1][0]):
            data.append(x)
    if len(data) < 2:
        raise ValueError("the time history has fewer than two samples")
    return head, np.array(data)


def crash_arrays(th_csv: str, mass_kg: float, velocity_ms: float,
                  filter_ms: float = 0.3) -> dict[str, np.ndarray]:
    """Time histories from an OpenCourant T01 CSV (units g-mm-ms).

    Wall columns hold cumulative normal impulse [N*ms]; force = d(impulse)/dt.
    Impactor displacement follows from its momentum: v = v0 - I/M. It is the impactor's travel from
    its start position, so it includes the initial gap. The moving average takes the samples beyond
    either end as 0: the force within filter_ms / 2 of the ends reads low.
    """
    return _crash_arrays(*_th_table(th_csv), mass_kg, velocity_ms, filter_ms)


def _crash_arrays(head: list[str], data: np.ndarray, mass_kg: float, velocity_ms: float,
                  filter_ms: float) -> dict[str, np.ndarray]:
    t = data[:, 0]

    def col(pred) -> int:
        for i, h in enumerate(head):
            if pred(h):
                return i
        raise KeyError(f"column not found in {head}")

    def wall_fz(wall_id: int) -> int:
        first = col(lambda h: h.startswith(RWALL_TH_TITLE) and re.search(rf"\s{wall_id}\s", h))
        return first + 2  # FNZ

    imp_base = np.abs(data[:, wall_fz(FIXED_WALL_ID)])
    imp_top = np.abs(data[:, wall_fz(IMPACTOR_WALL_ID)])
    dt = max(np.median(np.diff(t)), 1e-12)
    n = max(round(filter_ms / dt), 1)
    mass_g = mass_kg * 1000.0
    v = velocity_ms - imp_top / mass_g  # mm/ms
    return {
        "time_ms": t,
        "force_kN": _moving_average(np.gradient(imp_base, t), n) / 1000.0,
        # before the first sample the impactor flew freely if it has no impulse yet (_history says so)
        "displacement_mm": velocity_ms * t[0] + np.concatenate(
            [[0.0], np.cumsum(0.5 * (v[1:] + v[:-1]) * np.diff(t))]),
        "velocity_ms": v,
        "internal_energy_J": data[:, col(lambda h: h.endswith(" IE"))] / 1000.0,  # mJ -> J
        "impactor_energy_J": 0.5 * mass_kg * v**2,
    }


# output intervals that may be missing in one place (start, end or between two samples) of a time history
# that still counts as complete: a stray broken row does no harm, as the impulses are cumulative
MISSING_INTERVALS = 2


def _history(head: list[str], data: np.ndarray, v: np.ndarray, velocity_ms: float, rows: int,
             th_dt_ms: float | None, end_time_ms: float | None) -> dict:
    """Whether the samples cover the run, from before the contact to its end, without a large hole.
    The solver writes the first step after each th_dt_ms, so samples are up to one step further apart."""
    t = data[:, 0]
    gaps = np.diff(t)
    dt = th_dt_ms or float(np.median(gaps))
    step = float(data[:, head.index("TIME STEP")].max()) if "TIME STEP" in head else 0.1 * dt
    allowed = (MISSING_INTERVALS + 1) * dt + step
    k = int(gaps.argmax())
    why = []
    if t[0] > allowed or v[0] < velocity_ms * (1 - 1e-9):
        why.append(f"it starts at {t[0]:.4g} ms" + (", after the contact" if v[0] < velocity_ms * (1 - 1e-9) else ""))
    if gaps[k] > allowed:
        why.append(f"no samples between {t[k]:.4g} and {t[k + 1]:.4g} ms")
    if end_time_ms and t[-1] < end_time_ms - allowed:
        why.append(f"it ends at {t[-1]:.4g} of {end_time_ms:.4g} ms")
    out = {"history_complete": 0 if why else 1, "history_dropped_rows": rows - len(t),
           "history_max_gap_ms": round(float(gaps[k]), 4)}
    if why:
        out["_warnings"] = ["the time history is incomplete (" + "; ".join(why) + "): the run is not compared with others"]
    return out


def _crash_checks(head: list[str], data: np.ndarray) -> dict:
    """What the solver's energies and masses say about the run, for a reader to judge (no limits here).
    A check whose columns are missing is left out."""
    def column(name: str) -> np.ndarray | None:
        i = [k for k, h in enumerate(head) if h == name]
        return data[:, i[0]] if i else None

    def part(var: str) -> np.ndarray | None:
        i = [k for k, h in enumerate(head) if h.endswith(f" {var}")]
        return data[:, i].sum(axis=1) if i else None

    out = {}
    names = ("INTERNAL ENERGY", "KINETIC ENERGY", "ROTATION ENERGY", "EXTERNAL WORK", "CONTACT ENERGY",
             "HOURGLASS ENERGY")
    ie, ke, rot, work, contact, hourglass = (column(n) for n in names)
    if all(x is not None for x in (ie, ke, rot, work, contact, hourglass)):
        total = ie + ke + rot + contact + hourglass - work
        if total[0] > 0:
            err = 100 * (total / total[0] - 1)
            out["energy_balance_error_pct"] = round(float(err[np.argmax(np.abs(err))]), 3)
    if ie is not None and ie[-1] > 0:
        if contact is not None:
            out["contact_energy_ratio"] = round(float(contact[-1] / ie[-1]), 5)
            out["contact_energy_max_ratio"] = round(float(np.abs(contact).max() / ie[-1]), 5)
        # shells with physical stabilization (QEPH) report theirs per part only
        shares = [np.abs(x).max() for x in (hourglass, part("HE")) if x is not None]
        if shares:
            out["hourglass_energy_ratio"] = round(float(max(shares) / ie[-1]), 5)
    # relative to the tube: the total mass is nearly all impactor
    added, mass = column("ADDED MASS"), part("MASS")
    if added is not None and mass is not None and mass[0] > 0:
        out["added_mass_pct"] = round(float(100 * added.max() / mass[0]), 3) + 0.0  # no "-0"
    return out


# a force in the last fifth of the crush of this much of the peak: the last folds close just before the
# impactor stops, and how high they drive the force depends on the mesh (by 27 % in the comparison of
# MeshNavo and Gmsh, docs/validation/0.9.0-release-qualification.md), so either may be the peak
LATE_FORCE_RATIO = 0.8


def late_force(travel_mm: np.ndarray, force_kn: np.ndarray) -> float | None:
    """Largest force from 80 % of the largest travel on, as a share of the largest force of the run."""
    peak = float(force_kn.max())
    end = float(travel_mm.max())
    if not peak > 0 or not end > 0:
        return None
    return float(force_kn[int(np.argmax(travel_mm >= 0.8 * end)):].max()) / peak


def crash_kpis(th_csv: str, mass_kg: float, velocity_ms: float, filter_ms: float = 0.3,
               gap_mm: float | None = None, th_dt_ms: float | None = None,
               end_time_ms: float | None = None) -> dict:
    """KPIs of a crash box run; {} when the history has fewer than two samples.

    max_crush_mm is the impactor's largest travel from its start, initial gap included.
    crush_stroke_mm counts from the first contact: the tube's largest shortening, before any spring-back
    (None when the impactor has not touched the tube). The contact lies between the last sample without
    and the first with an impulse on the impactor; gap_mm places it there, otherwise the stroke is too
    long by up to crush_stroke_tol_mm. The end is where the speed, linear between two samples,
    reaches 0; max_crush_mm is the largest value at a sample, as in earlier versions. In a run that ends
    before the impactor stops, both are the values so far.

    th_dt_ms and end_time_ms (what the run was asked to write) tell whether the history is complete.
    late_force_ratio: the largest force of the last fifth of the crush (and after it) over peak_force_kN;
    from LATE_FORCE_RATIO on the peak force depends on details of the mesh.
    crush_complete: 1 when it is and the impactor has stopped, judged on unrounded values, else 0.
    Without the start of the history the travel is not known: what follows from it is None.
    """
    try:
        head, data = _th_table(th_csv)
    except ValueError:
        return {}
    a = _crash_arrays(head, data, mass_kg, velocity_ms, filter_ms)
    raw = _crash_arrays(head, data, mass_kg, velocity_ms, 0.0)["force_kN"]
    travel, v = a["displacement_mm"], a["velocity_ms"]
    crush = float(a["displacement_mm"].max())
    absorbed_j = float(a["internal_energy_J"][-1])
    peak_kn = float(a["force_kN"].max())
    initial_j = 0.5 * mass_kg * velocity_ms**2
    mean_kn = absorbed_j / crush if crush > 0 else 0.0  # J/mm = kN
    touched = np.flatnonzero(v < velocity_ms * (1 - 1e-9))
    contact_ms = stroke = tol = stop_ms = None
    deepest = crush
    stopped = np.flatnonzero(v <= 0)
    if len(stopped):
        k = int(stopped[0])
        stop_ms = float(a["time_ms"][k])
        if k:
            back = (stop_ms - float(a["time_ms"][k - 1])) * float(v[k - 1] / (v[k - 1] - v[k]))
            stop_ms = float(a["time_ms"][k - 1]) + back
            deepest = float(travel[k - 1]) + 0.5 * float(v[k - 1]) * back
    if len(touched):
        k = int(touched[0])
        before, after = (float(travel[k - 1]) if k else 0.0), float(travel[k])
        known = gap_mm is not None and before - 1e-6 <= gap_mm <= after + 1e-6
        contact_ms, tol = round(float(a["time_ms"][k]), 3), 0.0 if known else round(after - before, 3)
        stroke = round(deepest - (gap_mm if known else before), 2)
    lost_j = initial_j - float(a["impactor_energy_J"][-1])
    # work of the charted curve (force at the fixed base over the impactor's travel) against the energy
    # the impactor lost. The two are not at the same point: a delay between them moves it away from 1
    f = a["force_kN"]
    work_j = float(np.sum(0.5 * (f[1:] + f[:-1]) * np.diff(travel)))
    rows = sum(1 for line in th_csv.splitlines() if line.strip()) - 1
    history = _history(head, data, v, velocity_ms, rows, th_dt_ms, end_time_ms)
    out = {
        "absorbed_energy_J": round(absorbed_j, 1),
        "initial_kinetic_energy_J": round(initial_j, 1),
        "energy_absorption_ratio": round(absorbed_j / initial_j, 4) if initial_j > 0 else None,
        # the impactor's kinetic energy at the end, in either direction
        "residual_energy_ratio": round(float(a["velocity_ms"][-1] / velocity_ms) ** 2, 4) if velocity_ms else None,
        "max_crush_mm": round(crush, 2),
        "crush_stroke_mm": stroke,
        "contact_time_ms": contact_ms,
        "crush_stroke_tol_mm": tol,
        "stop_time_ms": round(stop_ms, 3) if stop_ms is not None else None,
        "crush_complete": int(len(stopped) > 0 and history["history_complete"] == 1),
        "peak_force_kN": round(peak_kn, 2),
        "peak_force_raw_kN": round(float(raw.max()), 2),
        "late_force_ratio": round(late, 3) if (late := late_force(travel, a["force_kN"])) is not None else None,
        "mean_force_kN": round(mean_kn, 2),
        "crush_force_efficiency": round(mean_kn / peak_kn, 3) if peak_kn else None,
        "final_impactor_velocity_ms": round(float(v[-1]), 6),
        "end_time_ms": round(float(a["time_ms"][-1]), 3),
        "base_force_work_ratio": round(work_j / lost_j, 4) if lost_j > 1e-6 * initial_j else None,
    } | _crash_checks(head, data) | history
    if v[0] < velocity_ms * (1 - 1e-9):  # it had already hit the tube at the first sample
        out |= dict.fromkeys(("max_crush_mm", "crush_stroke_mm", "crush_stroke_tol_mm", "contact_time_ms",
                              "mean_force_kN", "late_force_ratio", "crush_force_efficiency", "base_force_work_ratio"))
    return out


def _downsample(arrays: dict[str, np.ndarray], max_points: int) -> dict[str, list[float]]:
    n = len(next(iter(arrays.values())))
    idx = np.unique(np.linspace(0, n - 1, min(n, max_points)).round().astype(int))
    return {k: [round(float(x), 6) for x in v[idx]] for k, v in arrays.items()}


def crash_series(th_csv: str, mass_kg: float, velocity_ms: float, max_points: int = 400) -> dict:
    """Downsampled histories for charts (force-displacement, energies over time)."""
    return _downsample(crash_arrays(th_csv, mass_kg, velocity_ms), max_points)


def engine_status(engine_out: str) -> dict:
    """How the engine ended. energy_error_pct is the ERROR column of its listing (one decimal) where it is
    furthest from 0: (internal + kinetic - external work) against the start. Contact energy and
    hourglass energy are not in it, so what they take shows as a negative error."""
    cycles = re.search(r"TOTAL NUMBER OF CYCLES\s*:\s*(\d+)", engine_out)
    errors = [float(x) for x in re.findall(r"^\s*\d+\s+[\d.E+-]+\s+[\d.E+-]+\s.*?(-?\d*\.\d+)%", engine_out, re.MULTILINE)]
    return {
        "normal_termination": "NORMAL TERMINATION" in engine_out,
        "cycles": int(cycles.group(1)) if cycles else None,
    } | ({"energy_error_pct": max(errors, key=abs) + 0.0} if errors else {})


def _coeff_table(coefficient_dat: str) -> tuple[dict[str, int], np.ndarray]:
    cols: dict[str, int] = {}
    rows = []
    for line in coefficient_dat.splitlines():
        if line.startswith("# Time"):
            cols = {name: i for i, name in enumerate(line[1:].split())}
        elif line and not line.startswith("#"):
            rows.append([float(x) for x in line.split()])
    return cols, np.array(rows)


def force_coeffs(coefficient_dat: str, average_last: int = 50) -> dict:
    """Cd/Cl from OpenFOAM forceCoeffs coefficient.dat, averaged over the last iterations."""
    cols, data = _coeff_table(coefficient_dat)
    tail = data[-average_last:]
    out = {"iterations": int(data[-1, cols["Time"]])}
    for k in ("Cd", "Cl", "Cs"):
        if k in cols:
            out[k] = round(float(tail[:, cols[k]].mean()), 4)
            out[f"{k}_last"] = round(float(data[-1, cols[k]]), 4)
            out[f"{k}_std_last{average_last}"] = round(float(tail[:, cols[k]].std()), 4)
    return out


def coeff_series(coefficient_dat: str, max_points: int = 400) -> dict:
    cols, data = _coeff_table(coefficient_dat)
    arrays = {"iteration": data[:, cols["Time"]]}
    arrays |= {k: data[:, cols[k]] for k in ("Cd", "Cl") if k in cols}
    return _downsample(arrays, max_points)


def _merge_coeff_tables(texts: list[str]) -> tuple[dict[str, int], np.ndarray]:
    """Join forceCoeffs histories written by restarts (one file per start time).

    Later files win where times overlap, since a restart re-runs from its checkpoint."""
    cols: dict[str, int] = {}
    rows: dict[float, list[float]] = {}
    for text in texts:
        c, data = _coeff_table(text)
        if not len(data):
            continue
        cols = cols or c
        for r in data:
            rows[round(float(r[cols["Time"]]), 9)] = list(r)
    if not rows:
        return cols, np.zeros((0, 0))
    times = sorted(rows)
    return cols, np.array([rows[t] for t in times])


def transient_coeffs(texts: list[str], avg_start: float, lref: float, u_inf: float) -> dict:
    """Mean/RMS force coefficients after `avg_start` and the dominant shedding Strouhal number."""
    cols, data = _merge_coeff_tables(texts)
    if not len(data):
        return {}
    t = data[:, cols["Time"]]
    out: dict = {"sim_time_s": round(float(t[-1]), 4), "time_steps": len(t)}
    window = t >= avg_start
    if window.sum() < 10:
        return out | {"note": "not yet past the averaging start"}
    for k in ("Cd", "Cl"):
        if k in cols:
            y = data[window, cols[k]]
            out[f"{k}_mean"] = round(float(y.mean()), 4)
            out[f"{k}_rms"] = round(float(y.std()), 4)
    # Dominant lift frequency: linear detrend (slow drift otherwise wins), Welch average of
    # four half-overlapping Hann segments, peak searched in a plausible band 0.05 <= St <= 1
    # (St on lRef). A complex body has broadband loads, so this is "dominant", not "shedding".
    if "Cl" in cols and t[window][-1] - t[window][0] > 0.5:
        tw = t[window]
        dt = float(np.median(np.diff(tw)))
        grid = np.arange(tw[0], tw[-1], dt)
        y = np.interp(grid, tw, data[window, cols["Cl"]])
        x = np.arange(len(y))
        y = y - np.polyval(np.polyfit(x, y, 1), x)
        n = max(len(y) // 2, 16)
        segs = [y[i:i + n] for i in range(0, len(y) - n + 1, max(n // 2, 1))]
        spec = np.mean([np.abs(np.fft.rfft(seg * np.hanning(n))) ** 2 for seg in segs], axis=0)
        freq = np.fft.rfftfreq(n, dt)
        band = (freq * lref / u_inf >= 0.05) & (freq * lref / u_inf <= 1.0)
        if band.any():
            f = float(freq[band][np.argmax(spec[band])])
            out["dominant_cl_hz"] = round(f, 2)
            out["strouhal"] = round(f * lref / u_inf, 3)
    out["averaged_s"] = round(float(t[window][-1] - t[window][0]), 3)
    return out


def transient_series(texts: list[str], max_points: int = 1500) -> dict:
    cols, data = _merge_coeff_tables(texts)
    if not len(data):
        return {}
    arrays = {"time_s": data[:, cols["Time"]]}
    arrays |= {k: data[:, cols[k]] for k in ("Cd", "Cl") if k in cols}
    return _downsample(arrays, max_points)


def part_coeffs(texts: dict[str, str], average_last: int = 100) -> dict:
    """Mean Cd/Cl per named part (forceCoeffs_<name>) over the last iterations."""
    out = {}
    for name, text in texts.items():
        if not text:
            continue
        cols, data = _coeff_table(text)
        tail = data[-average_last:]
        for k in ("Cd", "Cl"):
            if k in cols:
                out[f"{k}_{name}"] = round(float(tail[:, cols[k]].mean()), 4)
    return out


def _force_table(text: str) -> np.ndarray:
    """OpenFOAM forces force.dat: time, total xyz, pressure xyz, viscous xyz (parentheses optional)."""
    rows = []
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        vals = line.replace("(", " ").replace(")", " ").split()
        try:
            rows.append([float(v) for v in vals[:4]])
        except ValueError:
            continue
    return np.array(rows) if rows else np.zeros((0, 4))


def impact_kpis(texts: dict[str, str], baseline_until: float = 0.05) -> dict:
    """Water impact on named parts: peak downward load above the pre-impact level, its time,
    and the downward impulse. Forces in N (interFoam uses real densities)."""
    out = {}
    for name, text in texts.items():
        d = _force_table(text)
        if len(d) < 5:
            continue
        t, fz = d[:, 0], d[:, 3]
        pre = t <= baseline_until
        f0 = float(np.median(fz[pre])) if pre.any() else float(fz[0])
        down = np.clip(-(fz - f0), 0, None)  # downward load caused by the water [N]
        i = int(np.argmax(down))
        out[f"peak_down_N_{name}"] = round(float(down[i]), 1)
        out[f"peak_time_s_{name}"] = round(float(t[i]), 4)
        out[f"impulse_Ns_{name}"] = round(float(np.trapezoid(down, t)), 2)
        out["sim_time_s"] = round(float(t[-1]), 4)
    return out


def impact_series(texts: dict[str, str], max_points: int = 1500) -> dict:
    tables = {n: _force_table(t) for n, t in texts.items() if t}
    tables = {n: d for n, d in tables.items() if len(d)}
    if not tables:
        return {}
    base = next(iter(tables.values()))
    arrays = {"time_s": base[:, 0]}
    for n, d in tables.items():
        arrays[f"Fz_{n}"] = np.interp(base[:, 0], d[:, 0], -d[:, 3])  # downward positive
    return _downsample(arrays, max_points)
