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


def crash_arrays(th_csv: str, mass_kg: float, velocity_ms: float,
                  filter_ms: float = 0.3) -> dict[str, np.ndarray]:
    """Time histories from an OpenCourant T01 CSV (units g-mm-ms).

    Wall columns hold cumulative normal impulse [N*ms]; force = d(impulse)/dt.
    Impactor displacement follows from its momentum: v = v0 - I/M.
    """
    rows = list(csv.reader(io.StringIO(th_csv)))
    head = [h.strip() for h in rows[0]]
    data = np.array([[float(x) for x in r] for r in rows[1:] if r], dtype=float)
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
        "displacement_mm": np.concatenate(
            [[0.0], np.cumsum(0.5 * (v[1:] + v[:-1]) * np.diff(t))]),
        "velocity_ms": v,
        "internal_energy_J": data[:, col(lambda h: h.endswith(" IE"))] / 1000.0,  # mJ -> J
        "impactor_energy_J": 0.5 * mass_kg * v**2,
    }


def crash_kpis(th_csv: str, mass_kg: float, velocity_ms: float, filter_ms: float = 0.3) -> dict:
    a = crash_arrays(th_csv, mass_kg, velocity_ms, filter_ms)
    crush = float(a["displacement_mm"].max())
    absorbed_j = float(a["internal_energy_J"][-1])
    peak_kn = float(a["force_kN"].max())
    initial_j = 0.5 * mass_kg * velocity_ms**2
    mean_kn = absorbed_j / crush if crush > 0 else 0.0  # J/mm = kN
    return {
        "absorbed_energy_J": round(absorbed_j, 1),
        "initial_kinetic_energy_J": round(initial_j, 1),
        "energy_absorption_ratio": round(absorbed_j / initial_j, 4) if initial_j > 0 else None,
        # the impactor's kinetic energy at the end, in either direction
        "residual_energy_ratio": round(float(a["velocity_ms"][-1] / velocity_ms) ** 2, 4) if velocity_ms else None,
        "max_crush_mm": round(crush, 2),
        "peak_force_kN": round(peak_kn, 2),
        "mean_force_kN": round(mean_kn, 2),
        "crush_force_efficiency": round(mean_kn / peak_kn, 3) if peak_kn else None,
        "final_impactor_velocity_ms": round(float(a["velocity_ms"][-1]), 3),
        "end_time_ms": round(float(a["time_ms"][-1]), 3),
    }


def _downsample(arrays: dict[str, np.ndarray], max_points: int) -> dict[str, list[float]]:
    n = len(next(iter(arrays.values())))
    idx = np.unique(np.linspace(0, n - 1, min(n, max_points)).round().astype(int))
    return {k: [round(float(x), 6) for x in v[idx]] for k, v in arrays.items()}


def crash_series(th_csv: str, mass_kg: float, velocity_ms: float, max_points: int = 400) -> dict:
    """Downsampled histories for charts (force-displacement, energies over time)."""
    return _downsample(crash_arrays(th_csv, mass_kg, velocity_ms), max_points)


def engine_status(engine_out: str) -> dict:
    cycles = re.search(r"TOTAL NUMBER OF CYCLES\s*:\s*(\d+)", engine_out)
    return {
        "normal_termination": "NORMAL TERMINATION" in engine_out,
        "cycles": int(cycles.group(1)) if cycles else None,
    }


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
