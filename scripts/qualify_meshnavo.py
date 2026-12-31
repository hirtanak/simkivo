"""Qualify MeshNavo, the default mesher of the crash box, against Gmsh: mesh checks over a spread of
designs, and OpenCourant solves of representative ones with both meshers. Exit code 1 when a limit is
broken. Every release runs it (integration.yml); what it covers is what the default is meant for.

    uv sync --group gmsh
    SIMKIVO_SOLVERS=$PWD/solvers solvers/opencourant/install.sh   # Linux
    SIMKIVO_SOLVERS=$PWD/solvers uv run --no-sync python scripts/qualify_meshnavo.py -o qualification

The solves run on this machine, one core each. Writes report.json (inputs, versions, mesh and result
numbers, limits), and per solve the deck, the logs and the time history; --compare judges such results
again without solving. Gmsh is the comparison, not the
truth: neither mesher's 5 mm result is converged, and no result was compared with a test.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
from pathlib import Path

import numpy as np
from simkivo_model.kpi import crash_arrays, crash_kpis, engine_status
from simkivo_model.meshers import load_mesher, mesh_step_shell
from simkivo_model.opencourant_deck import ImpactLoad, RunControl, write_deck
from simkivo_model.products.crashbox import CrashBoxParams, export, midsurface
from simkivo_model.shell_mesh import ShellMesh

MESHERS = ("gmsh", "meshnavo")
LOAD = ImpactLoad(mass_kg=50, velocity_ms=10)
RUN = RunControl(end_time_ms=20)

# solved with both meshers at 5 mm
SOLVES: dict[str, dict] = {
    "plain": {},
    "plain-t2.0": {"thickness": 2.0},
    "rectangular": {"width": 80, "depth": 50},
    "bead-x": {"beads": [{"z": 170, "faces": "x"}]},
    "bead-y-low": {"beads": [{"z": 60, "faces": "y"}]},
    "bead-xy": {"beads": [{"z": 170, "faces": "xy"}]},
    "bead-narrow": {"beads": [{"z": 150, "faces": "x", "width": 6, "depth": 3}]},
    "bead-near-end": {"beads": [{"z": 190, "faces": "x"}]},
    "beads-xy": {"beads": [{"z": 170, "faces": "x"}, {"z": 140, "faces": "y"}]},
    "beads-asymmetric": {"width": 70, "thickness": 1.8,
                         "beads": [{"z": 165, "faces": "x", "depth": 5}, {"z": 120, "faces": "xy", "width": 20},
                                   {"z": 50, "faces": "y", "depth": 2}]},
}
# solved at 3 mm too: what the meshers differ in at 5 mm must shrink with the element size
REFINED = ("bead-x", "bead-xy", "beads-xy")
# meshed only: (parameters, element size)
MESH_ONLY: list[tuple[dict, float]] = [
    *(({}, s) for s in (0.5, 1, 2, 3, 7.5, 10, 15, 20)),
    *((SOLVES["beads-asymmetric"], s) for s in (1, 2, 3, 10, 20)),
    *((SOLVES["bead-narrow"], s) for s in (1, 3, 10)),
    ({"width": 20, "depth": 20, "length": 60, "thickness": 0.8}, 5),
    ({"width": 200, "depth": 40, "length": 100}, 5),
    ({"width": 40, "depth": 200, "length": 800}, 10),
    ({"length": 1000, "beads": [{"z": z, "faces": f} for z, f in ((950, "x"), (900, "y"), (500, "xy"), (20, "x"))]}, 5),
    ({"beads": [{"z": 100, "width": 2, "depth": 1}]}, 5),
    ({"beads": [{"z": 100, "width": 60, "depth": 14, "faces": "xy"}]}, 5),
    ({"beads": [{"z": 170, "width": 12}, {"z": 157, "width": 12, "faces": "y"}]}, 5),  # 1 mm apart
    ({"beads": [{"z": 6.5, "width": 12}]}, 5),  # 0.5 mm from the end
]
LIMITS = {
    "mesh": {"aspect_max": 10.5, "angle_min": 40.0, "angle_max": 140.0},  # MeshNavo, every case
    # largest difference of MeshNavo from Gmsh, percent, by element size. The peak is that of the first
    # 90 % of the crush: a peak at the very end, when the last folds close just before the impactor stops,
    # changes with any detail of the mesh (bead-xy: 129 kN with Gmsh 4.15.2, 161 kN with 5.0.0). The
    # peak of the whole run, the KPI, is reported too, without a limit
    "crush_pct": {"5": 10.0, "3": 5.0, "2": 5.0}, "mean_force_pct": {"5": 10.0, "3": 5.0, "2": 5.0},
    "peak_force_pct": {"5": 15.0, "3": 5.0, "2": 5.0},
    "energy_balance_error_pct": 2.0,  # of a solve, absolute
    "rank_correlation": 0.9,  # Spearman, of the designs by crush, peak and mean force at 5 mm
}


def mesh_checks(mesh: ShellMesh, p: CrashBoxParams, size: float) -> tuple[dict, list[str]]:
    """Numbers of a tube's mesh and what is wrong with it."""
    problems = []
    cells = [list(c) for c in mesh.quads - 1] + [list(c) for c in mesh.trias - 1]
    directed = Counter(e for c in cells for e in itertools.pairwise([*c, c[0]]))
    if max(directed.values()) > 1:
        problems.append("neighbours with opposite normals, or an edge of more than two elements")
    free = [e for e in directed if (e[1], e[0]) not in directed]
    after = dict(free)
    loops, seen = [], set()
    for start in after:
        loop, n = [], start
        while n not in seen and n in after:
            seen.add(n)
            loop.append(n)
            n = after[n]
        if loop:
            loops.append(sorted(set(np.round(mesh.nodes[loop, 2], 6))))
    if len(after) != len(free) or sorted(loops) != [[0.0], [round(p.length, 6)]]:
        problems.append(f"free edges other than the two ends: loops at z = {loops[:6]}")
    if set(range(len(mesh.nodes))) != {n for c in cells for n in c}:
        problems.append("nodes without an element")
    if len(np.unique(np.round(mesh.nodes, 5), axis=0)) != len(mesh.nodes):
        problems.append("two nodes in one place")
    # an open tube in one piece: V - E + F = 0
    edges = len({frozenset(e) for e in directed})
    if len(mesh.nodes) - edges + len(cells) != 0:
        problems.append("not one open tube")

    angles, areas, aspect, warp, lengths = [], [], [], [], []
    for conn in (mesh.quads, mesh.trias):
        if not len(conn):
            continue
        x = mesh.nodes[conn - 1]
        nxt, prv = np.roll(x, -1, axis=1) - x, np.roll(x, 1, axis=1) - x
        ln = np.linalg.norm(nxt, axis=2)
        corner = np.cross(nxt, prv)  # normal at each corner, length = Jacobian
        mean = corner.sum(axis=1)
        mean /= np.linalg.norm(mean, axis=1)[:, None]
        jac = np.einsum("ijk,ik->ij", corner, mean)
        if jac.min() <= 1e-9 * size**2:
            problems.append(f"{int((jac.min(axis=1) <= 1e-9 * size**2).sum())} degenerate or inverted elements")
        cosine = np.einsum("ijk,ijk->ij", nxt, prv) / ln / np.linalg.norm(prv, axis=2)
        angles.append(np.degrees(np.arccos(np.clip(cosine, -1, 1))).ravel())
        areas.append(jac.sum(axis=1) / (4 if conn.shape[1] == 4 else 6))
        aspect.append(ln.max(axis=1) / ln.min(axis=1))
        lengths.append(ln.ravel())
        unit = corner / np.linalg.norm(corner, axis=2)[:, :, None]
        warp.append(np.degrees(np.arccos(np.clip(np.einsum("ijk,ik->ij", unit, mean).min(axis=1), -1, 1))))
    ang, asp, ln = np.concatenate(angles), np.concatenate(aspect), np.concatenate(lengths)
    area, cad = float(np.concatenate(areas).sum()), midsurface(p).Area()
    if abs(area / cad - 1) > 1e-6:
        problems.append(f"area {area:.6g} mm2 instead of {cad:.6g}")
    return {
        "nodes": len(mesh.nodes), "elements": len(cells), "quad_ratio": len(mesh.quads) / len(cells),
        "edge_over_size": {k: round(float(v) / size, 3) for k, v in zip(
            ("min", "p5", "p50", "p95", "max"), np.percentile(ln, (0, 5, 50, 95, 100)))},
        "aspect_max": round(float(asp.max()), 2), "aspect_p95": round(float(np.percentile(asp, 95)), 2),
        "angle_min": round(float(ang.min()), 1), "angle_max": round(float(ang.max()), 1),
        "warp_max_deg": round(float(np.concatenate(warp).max()), 3), "area_mm2": round(area, 3),
    }, problems


def build(case: Path, params: dict, size: float, mesher: str) -> tuple[dict, list[str]]:
    case.mkdir(parents=True, exist_ok=True)
    p = CrashBoxParams.model_validate(params)
    export(p, str(case / "midsurface.step"))
    t0 = time.perf_counter()
    mesh, info = mesh_step_shell(case / "midsurface.step", size, mesher)
    seconds = time.perf_counter() - t0
    numbers, problems = mesh_checks(mesh, p, size)
    write_deck(case, "CRASHBOX", mesh, p.thickness, load=LOAD, run=RUN)
    deck = hashlib.sha256((case / "CRASHBOX_0000.rad").read_bytes()).hexdigest()
    return {"mesher_versions": info["mesher_versions"], "mesh_seconds": round(seconds, 3), "deck_sha256": deck, **numbers}, problems


def solve(case: Path) -> tuple[dict, list[str]]:
    run = Path(os.environ["SIMKIVO_SOLVERS"]) / "opencourant/run.sh"
    t0 = time.perf_counter()
    with (case / "run.log").open("w") as log:
        code = subprocess.run([str(run), "CRASHBOX_0000.rad", "1"], cwd=case, stdout=log,
                              stderr=subprocess.STDOUT, check=False).returncode
    seconds = time.perf_counter() - t0
    history = case / "CRASHBOXT01.csv"
    out = {"exit_code": code, "seconds": round(seconds, 1)}
    if history.exists():
        out |= engine_status((case / "CRASHBOX_0001.out").read_text(errors="replace"))
        out |= crash_kpis(history.read_text(), LOAD.mass_kg, LOAD.velocity_ms, gap_mm=LOAD.gap_mm,
                          th_dt_ms=RUN.th_dt_ms, end_time_ms=RUN.end_time_ms)
    for f in case.iterdir():  # animations and restart files are large
        if f.name.startswith("CRASHBOXA") or f.suffix in (".rst", ".vtk"):
            f.unlink()
    problems = []
    if code or out.get("crush_complete") != 1:
        problems.append("the solve failed, or its history or crush is not complete")
    elif abs(out["energy_balance_error_pct"]) > LIMITS["energy_balance_error_pct"]:
        problems.append(f"energy balance error {out['energy_balance_error_pct']} %")
    return out, problems


def loading(case: Path) -> tuple[np.ndarray, np.ndarray]:
    """Travel and force up to the largest travel."""
    c = crash_arrays((case / "CRASHBOXT01.csv").read_text(), LOAD.mass_kg, LOAD.velocity_ms)
    end = int(np.argmax(c["displacement_mm"])) + 1
    return c["displacement_mm"][:end], c["force_kN"][:end]


def main_peak(case: Path) -> float:
    x, f = loading(case)
    return round(float(f[x <= 0.9 * x[-1]].max()), 2)


def curve_difference(a: Path, b: Path) -> float:
    """Mean difference of the force over the travel, percent of the mean force (up to the smaller crush)."""
    curves = [loading(a), loading(b)]
    x = np.linspace(LOAD.gap_mm, min(c[0][-1] for c in curves), 500)
    fa, fb = (np.interp(x, *c) for c in curves)
    return float(100 * np.abs(fb - fa).mean() / fa.mean())


def spearman(a: list[float], b: list[float]) -> float:
    ranks = [np.argsort(np.argsort(v)) for v in (a, b)]
    return float(np.corrcoef(*ranks)[0, 1])


def compare(out: Path, report: dict, note) -> None:
    """MeshNavo against Gmsh for the solves of the report that are sound."""
    results = {(r["name"], r["size"], r["mesher"]): r for r in report["solves"] if not r["problems"]}
    cases = {k: out / f"{k[0]}-{k[1]:g}-{k[2]}" for k in results}
    for k, r in results.items():
        r["main_peak_force_kN"] = main_peak(cases[k])
    both = [(n, s) for n, s, m in results if m == "gmsh" and (n, s, "meshnavo") in results]
    keys = {"crush_pct": "max_crush_mm", "peak_force_pct": "main_peak_force_kN", "mean_force_pct": "mean_force_kN"}
    for name, size in both:
        g, n = (results[name, size, m] for m in MESHERS)
        diff = {k: round(100 * (n[v] / g[v] - 1), 2) for k, v in keys.items()}
        whole = round(100 * (n["peak_force_kN"] / g["peak_force_kN"] - 1), 2)
        curve = curve_difference(*(cases[name, size, m] for m in MESHERS))
        report["comparison"].append({"name": name, "size": size, **diff, "whole_run_peak_pct": whole,
                                     "curve_pct": round(curve, 2)})
        note(f"{name} at {size:g} mm, MeshNavo to Gmsh: {diff}, peak of the whole run {whole}, force curve {curve:.1f} %",
             [f"{k} {d} over {LIMITS[k][f'{size:g}']}" for k, d in diff.items() if abs(d) > LIMITS[k][f"{size:g}"]])
    for size in (5.0, 3.0):
        names = [n for n, s in both if s == size]
        if len(names) < 5:
            continue
        for v in (*keys.values(), "peak_force_kN"):
            rho = spearman(*([results[n, size, m][v] for n in names] for m in MESHERS))
            report.setdefault("rank_correlation", {}).setdefault(f"{size:g}", {})[v] = round(rho, 3)
            limit = LIMITS["rank_correlation"] if v != "peak_force_kN" else None
            note(f"order of {len(names)} designs by {v} at {size:g} mm: rank correlation {rho:.3f}",
                 [f"below {limit}"] if limit and rho < limit else [])
        # the designs no other beats in both, crush and peak force: recorded, without a limit
        report.setdefault("pareto", {})[f"{size:g}"] = {m: [n for n in names if not any(
            all(results[o, size, m][v] < results[n, size, m][v] for v in ("max_crush_mm", "peak_force_kN"))
            for o in names)] for m in MESHERS}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out", type=Path, default=Path("qualification"))
    ap.add_argument("--jobs", type=int, default=os.cpu_count(), help="solves at once")
    ap.add_argument("--mesh-only", action="store_true")
    ap.add_argument("--refine-all", action="store_true", help="solve every design at 3 mm too, and the refined ones at 2 mm (over an hour)")
    ap.add_argument("--compare", action="store_true", help="only judge the solves in the output directory again")
    a = ap.parse_args()
    if a.compare:
        report = json.loads((a.out / "report.json").read_text())
        failed = [f"{r['name']}-{r['size']:g}-{r['mesher']}: {p}" for r in report["solves"] for p in r["problems"]]
        report |= {"limits": LIMITS, "comparison": [], "failed": failed}

        def show(what: str, problems: list[str]) -> None:
            print(("FAIL  " if problems else "ok    ") + what + "".join(f"\n      {p}" for p in problems))
            failed.extend(f"{what}: {p}" for p in problems)

        compare(a.out, report, show)
        (a.out / "report.json").write_text(json.dumps(report, indent=1, default=float))
        sys.exit(bool(failed))
    if a.out.exists():
        shutil.rmtree(a.out) if (a.out / "report.json").exists() else sys.exit(f"{a.out} exists")
    a.out.mkdir(parents=True)
    for m in MESHERS:  # Gmsh first: before CadQuery
        load_mesher(m)

    failed: list[str] = []
    report: dict = {
        "platform": platform.platform(), "python": platform.python_version(), "cpus": os.cpu_count(),
        "versions": {n: version(n) for n in ("simkivo-model", "simkivo-gmsh", "gmsh", "meshnavo", "cadquery", "cadquery-ocp")},
        "load": LOAD.model_dump(), "run": RUN.model_dump(), "limits": LIMITS, "meshes": [], "solves": [],
        "comparison": [], "failed": failed}

    def finish() -> None:
        (a.out / "report.json").write_text(json.dumps(report, indent=1, default=float))

    def note(what: str, problems: list[str]) -> None:
        print(("FAIL  " if problems else "ok    ") + what + "".join(f"\n      {p}" for p in problems), flush=True)
        failed.extend(f"{what}: {p}" for p in problems)
        finish()

    cases = [(f"mesh-{i:02d}", p, s) for i, (p, s) in enumerate(MESH_ONLY)]
    solves = [(n, p, 5.0) for n, p in SOLVES.items()] + [(n, SOLVES[n], 3.0) for n in (SOLVES if a.refine_all else REFINED)]
    solves += [(n, SOLVES[n], 2.0) for n in REFINED if a.refine_all]
    todo = []
    for name, params, size in cases + solves:
        for m in MESHERS:
            case = a.out / f"{name}-{size:g}-{m}"
            row = {"name": name, "params": params, "size": size, "mesher": m}
            try:
                numbers, problems = build(case, params, size, m)
            except Exception as e:  # noqa: BLE001 - a design that cannot be meshed is a result
                numbers, problems = {}, [f"{type(e).__name__}: {e}"]
            q = LIMITS["mesh"]
            if numbers and m == "meshnavo" and (numbers["aspect_max"] > q["aspect_max"] or numbers["angle_min"] < q[
                    "angle_min"] or numbers["angle_max"] > q["angle_max"]):
                problems.append(f"element shapes outside {q}")
            report["meshes"].append(row | numbers | {"problems": problems})
            # Gmsh is only the comparison: what it does with a design nobody solves is recorded
            note(f"{case.name}: {numbers.get('elements')} elements, edges {numbers.get('edge_over_size')}, "
                 f"aspect {numbers.get('aspect_max')}, angles {numbers.get('angle_min')} to {numbers.get('angle_max')}",
                 problems if m == "meshnavo" or name in SOLVES else [])
            if name in SOLVES and not problems:
                todo.append((name, size, m, case))
            else:
                shutil.rmtree(case)
    if a.mesh_only:
        sys.exit(bool(failed))

    results: dict[tuple, dict] = {}
    with ThreadPoolExecutor(a.jobs) as pool:
        for (name, size, m, case), (out, problems) in zip(todo, pool.map(lambda t: solve(t[3]), todo)):
            report["solves"].append({"name": name, "size": size, "mesher": m, **out, "problems": problems})
            note(f"{case.name}: crush {out.get('max_crush_mm')} mm, peak {out.get('peak_force_kN')} kN, "
                 f"mean {out.get('mean_force_kN')} kN, {out['seconds']} s", problems)
            if not problems:
                results[name, size, m] = out
    compare(a.out, report, note)
    finish()
    print(f"{len(failed)} failed; {a.out / 'report.json'}")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
