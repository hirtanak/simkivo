"""Product catalogue: how to build a case, which files to bring back, how to read KPIs."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel, Field, model_validator
from simkivo_model import kpi, meshers
from simkivo_model.meshers import Mesher
from simkivo_model.opencourant_deck import ImpactLoad, Material, RunControl
from simkivo_model.products import (
    bench_airfoil_flow,
    bench_airfoil_opt,
    bench_beam,
    bench_beam_section,
    bench_channel,
    bench_cylinder,
    bench_truss,
    crashbox,
)
from simkivo_model.products.ahmed import AhmedParams
from simkivo_model.products.crashbox import CrashBoxParams
from simkivo_model.products.motorbike_les import LesParams
from simkivo_model.products.motorbike_screen import ScreenParams
from simkivo_model.products.motorbike_screen import solid as screen_solid
from simkivo_model.products.motorbike_splash import SplashParams

from . import results


class CrashOptions(BaseModel):
    element_size_mm: float = Field(5.0, gt=0.5, le=20, title="Element size (mm)")
    mesher: Mesher = Field(meshers.DEFAULT, title="Mesher (gmsh: separate GPL package)")
    load: ImpactLoad = Field(default_factory=ImpactLoad, title="Impact load")
    run: RunControl = Field(default_factory=RunControl, title="Run control")


class AeroOptions(BaseModel):
    iterations: int = Field(400, ge=10, le=20000, title="Solver iterations")
    velocity_ms: float = Field(40.0, gt=0, title="Free-stream speed (m/s)")


@dataclass
class Trajectory:
    """What a trajectory model of a product learns: fields sampled on a common time grid from the
    first frame(s), given the design as fixed numbers."""

    fields: dict[str, str]  # series key -> unit (the key carries the unit, e.g. force_kN)
    roles: dict[str, str]  # scoring role (crush, force, energy) -> field
    dt: float  # common grid step, in the unit of `time`
    frames: int
    # (results dir, options, source "csv" | "series") -> arrays incl. `time`; {} when absent.
    # csv = the solver's full-resolution output, series = the downsampled series.json
    read: Callable[[Path, dict, str], dict[str, np.ndarray]]
    scalars: Callable[[dict], dict[str, float]]  # params -> numbers (ValueError: not representable)
    groups: Callable[[dict], tuple[str, str]]  # params -> (group judged by, display subgroup)
    condition: Callable[[dict], dict]  # options -> what runs must share (load, mesh, solver run)
    problem: Callable[[dict], str]  # options -> problem statement for the agent
    # solver KPI key -> field whose max on the common grid should match it (interpolation check)
    kpi_checks: dict[str, str] = field(default_factory=dict)
    time: str = "time_ms"
    time_unit: str = "ms"
    window: int = 1  # input frames
    gates: dict[str, float] = field(default_factory=dict)  # overrides of scoring.GATES
    # (params, options) -> the first frame of a design nobody computed, from the load case (memo
    # 15.6); fields it cannot give are in `initial_unknown` and set to 0. None: not offered
    initial: Callable[[dict, dict], list[float]] | None = None
    initial_unknown: tuple[str, ...] = ()
    # (rng, training scalars {name: values}) -> params of a random design like the training ones,
    # for proposing designs to compute (memo 15.7). None: not offered
    sample: Callable[[np.random.Generator, dict[str, np.ndarray]], dict] | None = None


@dataclass(frozen=True)
class Screening:
    """A product whose results compare designs but are no predictions: what to say wherever designs are
    chosen by them (analysis.cautions)."""
    text: str
    # KPI -> share of its value that another mesh of the same design can change (from the comparison of
    # the meshers, scripts/qualify_meshnavo.py, which fails when a decision changes without a caution)
    spread: dict[str, float]
    unsure: Callable[[dict], dict[str, str]]  # KPIs of a run -> {KPI not to be relied on: why}


@dataclass
class Product:
    name: str
    title: str
    solver: str
    params: type[BaseModel]
    options: type[BaseModel]
    # argv for `python -m simkivo_model.cli` (builds run in a subprocess: CadQuery/Gmsh are not
    # thread-safe and a crash there must not take the API down)
    build_args: Callable[[Path, dict, dict], list[str]]
    # remote files (globs, relative to the job workdir) fetched after the run
    results: list[str]
    kpis: Callable[..., dict]  # (results dir, options, params) -> KPIs
    series: Callable[[Path, dict], dict]
    # KPI keys shown in tables: (key, unit, better) with better "lower" | "higher" | "none"
    # ("none" = diagnostic, e.g. the cell count: shown, never ranked or optimised)
    kpi_columns: list[tuple[str, str, str]] = field(default_factory=list)
    # KPIs that tell how far a run can be trusted, (key, unit): shown with the run, without a limit
    checks: list[tuple[str, str]] = field(default_factory=list)
    # default objectives for studies and ranking, most important first (keys of kpi_columns)
    objectives: list[str] = field(default_factory=list)
    # what the KPIs of a completed run must satisfy to be compared at all ({kpi, op, value}, as a
    # study's constraints; a missing KPI does not): other runs are never ranked, in a front or
    # training data
    valid_when: list[dict] = field(default_factory=list)
    # KPIs that judge the run rather than measure it: a backfill replaces them in earlier runs
    judged: tuple[str, ...] = ()
    # options -> what runs must share for their KPIs to be compared or learnt from together (load,
    # mesh, solver run); None: options are not told apart (e.g. a study varies them)
    condition: Callable[[dict], dict] | None = None
    # set when the KPIs are good for comparing designs only
    screening: Screening | None = None
    # 3D views for the viewer: (results dir, options) -> {view name: mesh json}
    meshes: Callable[[Path, dict], dict[str, dict]] | None = None
    # the full-resolution surface field kept for field surrogates (results/field.npz):
    # (results dir, options) -> arrays (results.surface_field), {} when there is none
    field: Callable[[Path, dict], dict] | None = None
    # the parts of the surface a design changes, built without meshing (to predict its field):
    # params -> {group name: (vertices, triangles)} wound outwards; the rest comes from a computed run
    field_parts: Callable[[dict], dict] | None = None
    # live progress while RUNNING: a shell command run in the job workdir, and a parser
    # (stdout, options, params, previous progress) -> (progress, live series or None)
    progress_cmd: str | None = None
    progress: Callable[[str, dict, dict, dict], tuple[dict, dict | None]] | None = None
    # scheduler wall-clock limit; the cluster default (often 30 min) kills long transient runs
    walltime: str = "02:00:00"
    # the job script continues from its last checkpoint when run again in the same directory
    resumable: bool = False
    # time histories for trajectory models (the AutoSim export); None = not offered
    trajectory: Trajectory | None = None
    # the optional meshers it can use; more than one: the option `mesher` chooses
    meshers: tuple[str, ...] = ()
    # what stored options without an entry meant when they were written: later defaults differ
    legacy_options: dict | None = None

    def stored(self, options: dict | None) -> dict:
        """Options of an earlier run (cache, export), completed as they were meant."""
        return {**(self.legacy_options or {}), **(options or {})}

    def mesher(self, options: dict) -> str | None:
        """The optional mesher a case with these (complete or stored) options uses."""
        return self.stored(options).get("mesher", self.meshers[0]) if self.meshers else None

    def require_mesher(self, options: dict) -> None:
        """ValueError when this installation lacks the case's mesher. Never replaced by another one:
        the meshes, and so the results, differ."""
        mesher = self.mesher(options)
        if mesher and (why := meshers.problem(mesher)):
            raise meshers.MesherUnavailable(why)

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name, "title": self.title, "solver": self.solver,
            # optional meshers: name -> why it cannot be used here, None when it can
            "meshers": {m: meshers.problem(m) for m in self.meshers},
            "params_schema": self.params.model_json_schema(),
            "options_schema": self.options.model_json_schema(),
            "defaults": {"params": self.params().model_dump(), "options": self.options().model_dump()},
            "kpi_columns": [{"key": k, "unit": u, "better": b} for k, u, b in self.kpi_columns],
            "checks": [{"key": k, "unit": u} for k, u in self.checks],
            "objectives": self.objectives, "valid_when": self.valid_when, "walltime": self.walltime, "resumable": self.resumable,
            "screening": self.screening and self.screening.text,
            # KPI -> share of a limit within which the KPI does not decide it (analysis.decide)
            "spread": self.screening.spread if self.screening else {},
            "surface_field": self.field is not None and self.field_parts is not None,
            "trajectory": self.trajectory is not None and self.trajectory.initial is not None,
        }

    def uncertain(self, kpis: dict) -> dict[str, str]:
        """The KPIs of a run that order no designs and decide no limit, and why (analysis.reliable)."""
        return self.screening.unsure(kpis) if self.screening else {}

    @property
    def better(self) -> dict[str, str]:
        return {k: b for k, _, b in self.kpi_columns}


def _read(path: Path) -> str:
    return path.read_text(errors="replace") if path.exists() else ""


# --- crash box -------------------------------------------------------------------------

def _crash_build(out: Path, params: dict, options: dict) -> list[str]:
    o = CrashOptions.model_validate(options)
    return ["crashbox", "-o", str(out), "--params", json.dumps(params),
            "--size", str(o.element_size_mm), "--mesher", o.mesher, "--load", o.load.model_dump_json(),
            "--run", o.run.model_dump_json()]


def _crash_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    o = CrashOptions.model_validate(options)
    out = kpi.engine_status(_read(res / "CRASHBOX_0001.out"))
    th = _read(res / "CRASHBOXT01.csv")
    if th:
        out |= kpi.crash_kpis(th, o.load.mass_kg, o.load.velocity_ms, gap_mm=o.load.gap_mm,
                               th_dt_ms=o.run.th_dt_ms, end_time_ms=o.run.end_time_ms)
        if why := _crash_unsure(out).get("peak_force_kN"):
            out["_warnings"] = [*out.get("_warnings", []), why]
    return out


def _crash_unsure(kpis: dict) -> dict[str, str]:
    """The KPIs of a run that depend on details of its mesh, and why."""
    if not isinstance(kpis.get("peak_force_kN"), (int, float)):
        return {}
    late = kpis.get("late_force_ratio")
    if late is None:
        why = ("peak_force_kN is not judged: this run is from before late_force_ratio "
               "(`simkivo-api kpis backfill` adds it)")
    elif late >= kpi.LATE_FORCE_RATIO:
        why = (f"peak_force_kN is not reliable for this design: in the last fifth of the crush the force reaches {late:.0%} of it, "
               "and that depends on the mesh (two meshers differed by 27 % at 5 and at 3 mm; smaller elements do not "
               "settle it). Do not rank the design or decide a limit by it")
    else:
        return {}
    return {"peak_force_kN": why, "crush_force_efficiency": why.replace("peak_force_kN", "crush_force_efficiency", 1)}


_CRASH_SCREENING = Screening(
    "For comparing designs, not for absolute values: crush, mean and peak force of one design differ by up to "
    "10 to 15 % between two meshes (a peak force marked as not reliable by far more: 28 % was seen), and the model is not validated against tests. Check a chosen design, and one "
    "near a limit, independently.",
    spread={"max_crush_mm": 0.10, "crush_stroke_mm": 0.10, "mean_force_kN": 0.10, "peak_force_kN": 0.15,
            "crush_force_efficiency": 0.15},
    unsure=_crash_unsure)


def _crash_series(res: Path, options: dict) -> dict:
    o = CrashOptions.model_validate(options)
    th = _read(res / "CRASHBOXT01.csv")
    return kpi.crash_series(th, o.load.mass_kg, o.load.velocity_ms) if th else {}


def _crash_read(res: Path, options: dict, source: str) -> dict[str, np.ndarray]:
    if source == "series":
        path = res / "series.json"
        return {k: np.asarray(v, float) for k, v in json.loads(path.read_text()).items()} if path.exists() else {}
    o = CrashOptions.model_validate(options)
    th = _read(res / "CRASHBOXT01.csv")
    return kpi.crash_arrays(th, o.load.mass_kg, o.load.velocity_ms) if th else {}


def _crash_initial(params: dict, options: dict) -> list[float]:
    """Impactor at rest position with its impact speed; the base force at t = 0 (16-62 kN in the
    data, a 0.3 ms moving average) does not follow from the load case: 0."""
    o = CrashOptions.model_validate(options)
    return [0.0, o.load.velocity_ms, 0.0, 0.0]


def _crash_sample(rng: np.random.Generator, train: dict[str, np.ndarray]) -> dict:
    """Width and thickness uniform in the trained ranges, depth and length at the value most
    training designs have (a lone design of another size is no range to sample); 0, 1 (on x, y or
    both faces) or 2 beads (one on x, one on y, as in the training data) with heights uniform in
    the trained range."""
    def u(name: str) -> float:
        v = train[name]
        return round(float(rng.uniform(v.min(), v.max())), 2)

    def mode(name: str) -> float:
        vals, counts = np.unique(train[name], return_counts=True)
        return float(vals[np.argmax(counts)])

    z = np.concatenate([v[v > 0] for k, v in train.items() if k.startswith("bead_") and k.endswith("_z_mm")])
    zr = (float(z.min()), float(z.max())) if len(z) else (0.0, 0.0)
    base = {"width": u("width_mm"), "depth": mode("depth_mm"), "length": mode("length_mm"),
            "thickness": u("thickness_mm")}
    if not len(z):
        return base | {"beads": []}
    n = int(rng.integers(0, 3))
    faces = [] if n == 0 else [str(rng.choice(["x", "y", "xy"]))] if n == 1 else ["x", "y"]
    while True:
        beads = [{"z": round(float(rng.uniform(*zr)), 1), "faces": f} for f in faces]
        try:
            return CrashBoxParams.model_validate(base | {"beads": beads}).model_dump()
        except ValueError:  # overlapping beads: draw their heights again
            continue


# runs, exports and programs from before the choice of mesher have no entry: they used Gmsh
_LEGACY_CRASH = {"mesher": "gmsh"}


def _crash_condition(options: dict) -> dict:
    o = CrashOptions.model_validate({**_LEGACY_CRASH, **options}).model_dump()
    o["run"].pop("anim_frames", None)  # animation output only
    if o["mesher"] == "gmsh":
        del o["mesher"]
    return o


def _speed_condition(options: dict) -> dict:
    """Road vehicles: the air speed is the load case; iterations only control the convergence."""
    return {"velocity_ms": options.get("velocity_ms")}


def _crash_problem(options: dict) -> str:
    o, m = CrashOptions.model_validate({**_LEGACY_CRASH, **options}), Material()
    ke = 0.5 * o.load.mass_kg * o.load.velocity_ms**2
    by = "" if o.mesher == "gmsh" else " (mean edge length, meshed with MeshNavo)"
    return (
        "Each trajectory is one explicit-FE simulation (OpenCourant, g-mm-ms units) of a thin-walled "
        "steel rectangular tube (crash box) crushed axially by a rigid impactor. Impactor: "
        f"{o.load.mass_kg:g} kg rigid wall at {o.load.velocity_ms:g} m/s initial speed ({ke:g} J kinetic "
        f"energy), starting {o.load.gap_mm:g} mm above the tube top; the tube base is fixed on a rigid "
        f"wall. Shell elements of {o.element_size_mm:g} mm{by}. Tube: section width_mm x depth_mm, length "
        f"length_mm, wall thickness thickness_mm; {m.name} with Johnson-Cook plasticity sigma = "
        f"{m.a:g} + {m.b:g}*eps_p^{m.n:g} MPa (no strain-rate effect), rho {m.rho:g} g/mm^3, "
        f"E {m.E / 1000:g} GPa, nu {m.nu:g}. Optional crush-initiator beads (grooves pressed into "
        "the side walls): per face pair (x, y) the count bead_<face>_n and, from the struck end down, "
        "each bead's centre height above the base (bead_<face><k>_z_mm), depth and axial width; 0 = "
        "no bead; a bead on both face pairs counts on each. Fields: displacement_mm = impactor travel "
        "(crush plus the initial gap), velocity_ms = impactor speed (m/s = mm/ms, positive towards the tube), force_kN = "
        "reaction force at the fixed base (0.3 ms moving average), internal_energy_J = energy taken "
        "by the tube. The simulator gets the first frame and the design numbers and predicts the "
        "rest of the history.")


def _crash_meshes(res: Path, options: dict) -> dict[str, dict]:
    frames = sorted(res.glob("CRASHBOXA[0-9][0-9][0-9].vtk"))
    return {"Deformation": results.crash_mesh(frames)} if frames else {}


# --- Ahmed body ------------------------------------------------------------------------

def _aero_build(out: Path, params: dict, options: dict) -> list[str]:
    o = AeroOptions.model_validate(options)
    return ["ahmed", "-o", str(out), "--params", json.dumps(params),
            "--iterations", str(o.iterations), "--velocity", str(o.velocity_ms)]


_COEFF = "postProcessing/forceCoeffs1/0/coefficient.dat"


def _aero_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    text = _read(res / _COEFF)
    out = kpi.force_coeffs(text) if text else {}
    return out | _cells(res)


def _aero_series(res: Path, options: dict) -> dict:
    text = _read(res / _COEFF)
    return kpi.coeff_series(text) if text else {}


def _aero_meshes(res: Path, options: dict) -> dict[str, dict]:
    vtk_dir = res / "VTK"
    velocity = float(options.get("velocity_ms", 40.0))
    return {"Surface pressure": results.aero_mesh(vtk_dir, velocity)} if vtk_dir.exists() else {}


# surface groups of the motorbike (patch-name regexes, first match wins)
SCREEN_GROUPS = [("ground", r"lowerWall"), ("screen", r"motorBike_screen.*"),
                 ("helmet", r"motorBike_rider-(helmet|visor).*"), ("rider", r"motorBike_rider-.*"),
                 ("bike", r"motorBike_.*")]


def _screen_parts(params: dict) -> dict:
    import numpy as np
    shape = screen_solid(ScreenParams.model_validate(params)).val()
    verts, tris = shape.tessellate(0.0005, 0.1)
    return {"screen": (np.array([(q.x, q.y, q.z) for q in verts]), np.array(tris))}


def _screen_field(res: Path, options: dict) -> dict:
    # runs from before 0.6.1 wrote no pMean: their field is the last iteration's
    o = ScreenOptions.model_validate({k: v for k, v in options.items() if k in ScreenOptions.model_fields})
    return results.surface_field(res / "VTK", o.velocity_ms, SCREEN_GROUPS, o.average_iterations)


def _cells(res: Path) -> dict:
    for line in _read(res / "log.checkMesh").splitlines():
        if line.strip().startswith("cells:"):
            return {"cells": int(line.split()[-1])}
    return {}


def _parse_progress_lines(text: str) -> tuple[dict, str]:
    """Split progress output into KEY value header lines and the coefficient table."""
    head, table = {}, []
    for line in text.splitlines():
        parts = line.split(None, 1)
        if parts and parts[0] in ("STAGE", "TIME", "STEPS", "CELLS") and len(parts) == 2:
            head[parts[0]] = parts[1].strip()
        elif line.startswith("#") or (line[:1].isdigit()):
            table.append(line)
    return head, "\n".join(table)


def _eta(prev: dict, stage: str, done: float, total: float) -> dict:
    """Remaining wall time from progress made since the first observation of this stage."""
    import time as _time

    wall = _time.time()
    first = prev.get("_first") if prev.get("stage") == stage else None
    first = first or {"wall": wall, "done": done}
    out = {"_first": first}
    if done > first["done"] and total > done:
        rate = (done - first["done"]) / max(wall - first["wall"], 1e-6)
        out["eta_s"] = round((total - done) / rate)
    return out


# --- motorBike windscreen study (B1) --------------------------------------------------

class ScreenOptions(BaseModel):
    iterations: int = Field(500, ge=50, le=5000, title="Solver iterations")
    velocity_ms: float = Field(20.0, gt=0, title="Riding speed (m/s)")
    # the surface pressure kept for field surrogates is averaged over the last iterations: the
    # steady solution moves by 5-7 % between iterations, the average much less; 0 = the last one
    average_iterations: int = Field(200, ge=0, le=5000, title="Averaged last iterations (0 = off)")

    @model_validator(mode="after")
    def _average_within_run(self) -> ScreenOptions:
        if "average_iterations" not in self.model_fields_set:
            # the default never takes more than the second half of a short run
            self.average_iterations = min(self.average_iterations, self.iterations // 2)
        elif self.average_iterations >= self.iterations:
            raise ValueError(f"average_iterations ({self.average_iterations}) must be below "
                             f"iterations ({self.iterations})")
        return self


_PARTS = ("screen", "rider", "helmet")


def _screen_build(out: Path, params: dict, options: dict) -> list[str]:
    o = ScreenOptions.model_validate(options)
    return ["motorbike-screen", "-o", str(out), "--params", json.dumps(params),
            "--iterations", str(o.iterations), "--velocity", str(o.velocity_ms),
            "--average-iterations", str(o.average_iterations)]


def _screen_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    out = _aero_kpis(res, options)
    parts = {n: _read(res / f"postProcessing/forceCoeffs_{n}/0/coefficient.dat") for n in _PARTS}
    return out | kpi.part_coeffs(parts)


_STEADY_PROGRESS = (
    "if [ -f log.simpleFoam ]; then echo STAGE steady; "
    "echo TIME $(grep -a '^Time = ' log.simpleFoam | tail -1 | awk '{print $3}'); "
    "awk 'NR%5==1 || /^# Time/' postProcessing/forceCoeffs1/0/coefficient.dat 2>/dev/null; "
    "elif ls log.* >/dev/null 2>&1; then echo STAGE mesh; fi; "
    "echo CELLS $(grep -h 'cells:' log.checkMesh 2>/dev/null | head -1 | awk '{print $2}')"
)


def _steady_progress(text: str, options: dict, params: dict, prev: dict) -> tuple[dict, dict | None]:
    head, table = _parse_progress_lines(text)
    total = float(options.get("iterations", 500))
    prog: dict = {"stage": head.get("STAGE", "mesh")}
    if head.get("CELLS", "").isdigit():
        prog["cells"] = int(head["CELLS"])
    series = None
    if prog["stage"] == "steady" and head.get("TIME"):
        done = float(head["TIME"])
        prog |= {"done": done, "total": total, "fraction": round(min(done / total, 1), 4)}
        prog |= _eta(prev, "steady", done, total)
        series = kpi.coeff_series(table) if table.count("\n") > 2 else None
    return prog, series


# --- motorBike long transient DDES (A) ---------------------------------------------------

class LesOptions(BaseModel):
    pass


_LES_FORCES = "postProcessing/forces"


def _les_texts(res: Path) -> list[str]:
    files = sorted(res.glob(f"{_LES_FORCES}/*/coefficient*.dat"),
                   key=lambda f: (float(f.parent.name), f.name))
    return [f.read_text(errors="replace") for f in files]


def _les_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    p = LesParams.model_validate(params or {})
    return kpi.transient_coeffs(_les_texts(res), p.avg_start, lref=1.42, u_inf=20.0) | _cells(res)


def _les_series(res: Path, options: dict) -> dict:
    return kpi.transient_series(_les_texts(res))


def _les_meshes(res: Path, options: dict) -> dict[str, dict]:
    pp = res / "postProcessing"
    views = {}
    mid = sorted(pp.glob("framesPlanes/*/midPlane.vtp"))
    if mid:
        views["Mid-plane (animation)"] = results.surface_animation(mid, 20.0, target_tris=40_000,
                                                                   camera="side")
    body = sorted(pp.glob("framesBody/*/body.vtp"))
    if body:
        views["Body pressure (animation)"] = results.surface_animation(body, 20.0, target_tris=60_000)
    vort = sorted(pp.glob("framesVortices/*/vortices.vtp"), key=lambda f: float(f.parent.name))
    if vort:
        views["Vortices (final)"] = results.isosurface_snapshot(vort[-1])
    return views


_LES_PROGRESS = (
    "if [ -f log.pimpleFoam ]; then echo STAGE les; "
    "echo TIME $(grep -a '^Time = ' log.pimpleFoam | tail -1 | awk '{print $3}'); "
    "echo STEPS $(grep -ac '^Time = ' log.pimpleFoam); "
    "for c in $(ls postProcessing/forces/*/coefficient*.dat 2>/dev/null | sort -t/ -k3 -g); do "
    "awk 'NR%50==1 || /^# Time/' \"$c\"; done; "
    "elif [ -f log.simpleFoam ]; then echo STAGE steady; "
    "echo TIME $(grep -a '^Time = ' log.simpleFoam | tail -1 | awk '{print $3}'); "
    "elif ls log.* >/dev/null 2>&1; then echo STAGE mesh; fi; "
    "echo CELLS $(grep -h 'cells:' log.checkMesh 2>/dev/null | head -1 | awk '{print $2}')"
)


def _les_progress(text: str, options: dict, params: dict, prev: dict) -> tuple[dict, dict | None]:
    p = LesParams.model_validate(params)
    head, table = _parse_progress_lines(text)
    prog: dict = {"stage": head.get("STAGE", "mesh")}
    if head.get("CELLS", "").isdigit():
        prog["cells"] = int(head["CELLS"])
    series = None
    if prog["stage"] == "les" and head.get("TIME"):
        t = float(head["TIME"])
        prog |= {"done": t, "total": p.end_time, "unit": "s",
                 "fraction": round(min(t / p.end_time, 1), 4)}
        if head.get("STEPS", "").isdigit():
            prog["steps"] = int(head["STEPS"])
        prog |= _eta(prev, "les", t, p.end_time)
        if table:
            # each restart file starts with its own header: split on headers
            chunks = ["# Time" + c for c in table.split("# Time") if c.strip()]
            series = kpi.transient_series(chunks) or None
    elif prog["stage"] == "steady" and head.get("TIME"):
        prog |= {"done": float(head["TIME"]), "total": p.steady_iterations, "unit": "iterations"}
    return prog, series


# --- water on the motorBike (C1) -------------------------------------------------------

_SPLASH_PARTS = ("total", "rider")


def _splash_texts(res: Path) -> dict[str, str]:
    out = {}
    for n in _SPLASH_PARTS:
        files = sorted(res.glob(f"postProcessing/forces_{n}/*/force*.dat"),
                       key=lambda f: float(f.parent.name))
        out[n] = "\n".join(f.read_text(errors="replace") for f in files)
    return out


def _splash_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    out = kpi.impact_kpis(_splash_texts(res))
    for line in _read(res / "log.interFoam").splitlines()[::-1]:
        if "Refined from" in line or "Unrefined from" in line:
            out["final_cells"] = int(line.split()[-2])
            break
    return out


def _splash_series(res: Path, options: dict) -> dict:
    return kpi.impact_series(_splash_texts(res))


def _splash_meshes(res: Path, options: dict) -> dict[str, dict]:
    pp = res / "postProcessing"
    water = sorted(pp.glob("freeSurface/*/water.vtp"))
    body = sorted(pp.glob("bodySurface/*/body.vtp"))
    if not water:
        return {}
    return {"Water (animation)": results.isosurface_animation(water, body[-1] if body else None)}


_SPLASH_PROGRESS = (
    "if [ -f log.interFoam ]; then echo STAGE les; "
    "echo TIME $(grep -a '^Time = ' log.interFoam | tail -1 | awk '{print $3}'); "
    "echo STEPS $(grep -ac '^Time = ' log.interFoam); "
    "echo CELLS $(grep -a 'Refined from\\|Unrefined from' log.interFoam | tail -1 | awk '{print $(NF-1)}'); "
    "elif ls log.* >/dev/null 2>&1; then echo STAGE mesh; fi"
)


def _splash_progress(text: str, options: dict, params: dict, prev: dict) -> tuple[dict, dict | None]:
    p = SplashParams.model_validate(params)
    head, _ = _parse_progress_lines(text)
    prog: dict = {"stage": "les" if head.get("STAGE") == "les" else "mesh"}
    if head.get("CELLS", "").isdigit():
        prog["cells"] = int(head["CELLS"])
    if prog["stage"] == "les" and head.get("TIME"):
        t = float(head["TIME"])
        prog |= {"done": t, "total": p.end_time, "unit": "s", "fraction": round(min(t / p.end_time, 1), 4)}
        if head.get("STEPS", "").isdigit():
            prog["steps"] = int(head["STEPS"])
        prog |= _eta(prev, "les", t, p.end_time)
    return prog, None


# --- LLM-bench products (verification cases with reference solutions) --------------------

def _bench_build(cmd: str) -> Callable[[Path, dict, dict], list[str]]:
    return lambda out, params, options: [cmd, "-o", str(out), "--params", json.dumps(params),
                                         "--options", json.dumps(options)]


_BEAM_TIP = bench_beam.RESULT
_CHANNEL_FILES = ("section1", "section2", "flow_inlet", "flow_outlet")


def _no_result(out: dict) -> dict:
    # an empty result means the solver did not get far enough to write one
    return out or {"normal_termination": False}


def _beam_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    p = bench_beam.BeamParams.model_validate(params or {})
    return _no_result(bench_beam.kpis(_read(res / _BEAM_TIP), p, _read(res / "CONVERGED") or None))


def _beam_series(res: Path, options: dict) -> dict:
    params = json.loads(_read(res.parent / "case" / "params.json") or "{}")
    return bench_beam.series(_read(res / _BEAM_TIP), bench_beam.BeamParams.model_validate(params))


def _section_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    p = bench_beam_section.SectionParams.model_validate(params or {})
    return _no_result(bench_beam_section.kpis(_read(res / _BEAM_TIP), p, _read(res / "CONVERGED") or None))


def _section_series(res: Path, options: dict) -> dict:
    params = json.loads(_read(res.parent / "case" / "params.json") or "{}")
    return bench_beam_section.series(_read(res / _BEAM_TIP),
                                     bench_beam_section.SectionParams.model_validate(params))


def _truss_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    return _no_result(bench_truss.kpis(_read(res / bench_truss.RESULT)))


def _airfoil_flow_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    return _no_result(bench_airfoil_flow.kpis(_read(res / bench_airfoil_flow.RESULT)))


def _airfoil_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    return _no_result(bench_airfoil_opt.kpis(_read(res / bench_airfoil_opt.RESULT)))


def _channel_files(res: Path) -> dict[str, str]:
    return {k: _read(res / f"postProcessing/{k}/0/surfaceFieldValue.dat") for k in _CHANNEL_FILES}


def _channel_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    p = bench_channel.ChannelParams.model_validate(params or {})
    return _no_result(bench_channel.kpis(_channel_files(res), p))


def _channel_series(res: Path, options: dict) -> dict:
    params = json.loads(_read(res.parent / "case" / "params.json") or "{}")
    return bench_channel.series(_channel_files(res), bench_channel.ChannelParams.model_validate(params))


_CYL = {"coeff": "postProcessing/forceCoeffs1/0/coefficient.dat", "force": "postProcessing/forces1/0/force.dat",
        "probe": "postProcessing/surfaceProbes/0/p"}


def _cylinder_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    p = bench_cylinder.CylinderParams.model_validate(params or {})
    out = bench_cylinder.kpis(_read(res / _CYL["coeff"]), _read(res / _CYL["force"]),
                              _read(res / _CYL["probe"]), p)
    return _no_result(out | _cells(res) if out else out)


def _cylinder_series(res: Path, options: dict) -> dict:
    return bench_cylinder.series(_read(res / _CYL["coeff"]))


PRODUCTS: dict[str, Product] = {
    "crashbox": Product(
        name="crashbox", title="Crash box (axial impact)", solver="opencourant",
        params=CrashBoxParams, options=CrashOptions, build_args=_crash_build, meshes=_crash_meshes,
        meshers=("meshnavo", "gmsh"), legacy_options=_LEGACY_CRASH,
        results=["CRASHBOXT01.csv", "CRASHBOX_0000.out", "CRASHBOX_0001.out",
                 "CRASHBOXA[0-9][0-9][0-9].vtk", "job*.out"],
        kpis=_crash_kpis, series=_crash_series,
        trajectory=Trajectory(
            fields={"displacement_mm": "mm", "velocity_ms": "m/s", "force_kN": "kN",
                    "internal_energy_J": "J"},
            roles={"crush": "displacement_mm", "force": "force_kN", "energy": "internal_energy_J"},
            dt=0.05, frames=400, read=_crash_read,
            scalars=lambda p: crashbox.trajectory_scalars(CrashBoxParams.model_validate(p)),
            groups=lambda p: crashbox.design_group(CrashBoxParams.model_validate(p)),
            condition=_crash_condition, problem=_crash_problem,
            kpi_checks={"peak_force_kN": "force_kN", "max_crush_mm": "displacement_mm"},
            initial=_crash_initial, initial_unknown=("force_kN",), sample=_crash_sample),
        kpi_columns=[("absorbed_energy_J", "J", "higher"), ("max_crush_mm", "mm", "lower"),
                     # from the first contact, without the initial gap: for an allowable stroke
                     ("crush_stroke_mm", "mm", "lower"),
                     ("peak_force_kN", "kN", "lower"), ("mean_force_kN", "kN", "higher"),
                     ("crush_force_efficiency", "", "higher"),
                     # absorbed / impact energy, and the impactor's kinetic energy at the end / at
                     # the start: to ask for absorption with a constraint
                     ("energy_absorption_ratio", "", "none"), ("residual_energy_ratio", "", "none")],
        checks=[("energy_error_pct", "%"), ("energy_balance_error_pct", "%"), ("hourglass_energy_ratio", ""),
                ("contact_energy_ratio", ""), ("contact_energy_max_ratio", ""), ("added_mass_pct", "%"),
                ("base_force_work_ratio", ""),
                ("peak_force_raw_kN", "kN"), ("late_force_ratio", ""), ("contact_time_ms", "ms"), ("stop_time_ms", "ms"),
                ("crush_stroke_tol_mm", "mm"), ("history_complete", ""), ("history_max_gap_ms", "ms"),
                ("history_dropped_rows", "")],
        objectives=["max_crush_mm", "peak_force_kN"],
        # the impactor has stopped (or rebounds): in a run that ends before, crush and peak force
        # are those so far, and look better the earlier it ends. How much energy the tube must absorb is a requirement
        # of the design: a constraint of the study (energy_absorption_ratio, residual_energy_ratio)
        # Nor can a run be compared whose time history has holes. Both are in crush_complete (kpi.py)
        valid_when=[{"kpi": "crush_complete", "op": ">=", "value": 1}],
        judged=("crush_complete", "history_complete"),
        condition=_crash_condition, screening=_CRASH_SCREENING,
    ),
    "ahmed": Product(
        name="ahmed", title="Ahmed body (external aero)", solver="openfoam",
        params=AhmedParams, options=AeroOptions, build_args=_aero_build,
        results=[_COEFF, "log.checkMesh", "VTK", "job*.out"],
        kpis=_aero_kpis, series=_aero_series, meshes=_aero_meshes,
        kpi_columns=[("Cd", "", "lower"), ("Cl", "", "lower"), ("cells", "", "none"),
                     ("iterations", "", "none")],
        objectives=["Cd", "Cl"], condition=_speed_condition,
        progress_cmd=_STEADY_PROGRESS, progress=_steady_progress,
    ),
    "motorbike_screen": Product(
        name="motorbike_screen", title="Motorbike windscreen (steady aero)", solver="openfoam",
        params=ScreenParams, options=ScreenOptions, build_args=_screen_build,
        results=["postProcessing/forceCoeffs*/0/coefficient.dat", "log.checkMesh", "VTK", "job*.out"],
        kpis=_screen_kpis, series=_aero_series, meshes=_aero_meshes, field=_screen_field,
        field_parts=_screen_parts,
        kpi_columns=[("Cd", "", "lower"), ("Cl", "", "lower"), ("Cd_screen", "", "lower"),
                     ("Cd_helmet", "", "lower"), ("Cd_rider", "", "lower"), ("cells", "", "none")],
        objectives=["Cd", "Cd_helmet"], condition=_speed_condition,
        progress_cmd=_STEADY_PROGRESS, progress=_steady_progress,
    ),
    "motorbike_les": Product(
        name="motorbike_les", title="Motorbike transient DDES (long run)", solver="openfoam",
        params=LesParams, options=LesOptions,
        build_args=lambda out, params, options: ["motorbike-les", "-o", str(out), "--params",
                                                 json.dumps(params)],
        results=[_LES_FORCES, "log.checkMesh", "job*.out", "postProcessing/framesPlanes",
                 "postProcessing/framesBody",
                 "postProcessing/framesVortices/$(ls postProcessing/framesVortices | sort -g | tail -1)"],
        kpis=_les_kpis, series=_les_series, meshes=_les_meshes,
        kpi_columns=[("Cd_mean", "", "lower"), ("Cd_rms", "", "lower"), ("Cl_mean", "", "lower"),
                     ("strouhal", "", "none"), ("sim_time_s", "s", "none"), ("cells", "", "none")],
        objectives=["Cd_mean", "Cd_rms"],
        progress_cmd=_LES_PROGRESS, progress=_les_progress, walltime="24:00:00", resumable=True,
    ),
    "motorbike_splash": Product(
        name="motorbike_splash", title="Water dumped on the motorbike (VOF)", solver="openfoam",
        params=SplashParams, options=LesOptions,
        build_args=lambda out, params, options: ["motorbike-splash", "-o", str(out), "--params",
                                                 json.dumps(params)],
        results=["postProcessing/forces_total", "postProcessing/forces_rider",
                 "postProcessing/freeSurface", "postProcessing/bodySurface", "log.interFoam",
                 "job*.out"],
        kpis=_splash_kpis, series=_splash_series, meshes=_splash_meshes,
        kpi_columns=[("peak_down_N_total", "N", "lower"), ("peak_down_N_rider", "N", "lower"),
                     ("impulse_Ns_total", "N·s", "lower"), ("peak_time_s_total", "s", "none"),
                     ("final_cells", "", "none")],
        objectives=["peak_down_N_total", "impulse_Ns_total"],
        progress_cmd=_SPLASH_PROGRESS, progress=_splash_progress, walltime="24:00:00",
    ),
    "bench_beam": Product(
        name="bench_beam", title="Cantilever beam, end load (linear elastic)", solver="openfoam",
        params=bench_beam.BeamParams, options=bench_beam.BeamOptions, build_args=_bench_build("bench-beam"),
        results=[_BEAM_TIP, "CONVERGED", "job*.out"], kpis=_beam_kpis, series=_beam_series,
        kpi_columns=[("tip_deflection_m", "m", "lower"), ("reaction_force_n", "N", "none"),
                     ("root_moment_nm", "N·m", "none"), ("iterations", "", "none")],
        objectives=["tip_deflection_m"], walltime="00:30:00",
    ),
    "beam_section": Product(
        name="beam_section", title="Cantilever beam cross-section sizing (linear elastic)", solver="openfoam",
        params=bench_beam_section.SectionParams, options=bench_beam_section.SectionOptions,
        build_args=_bench_build("bench-beam-section"),
        results=[_BEAM_TIP, "CONVERGED", "job*.out"], kpis=_section_kpis, series=_section_series,
        kpi_columns=[("mass_kg", "kg", "lower"), ("tip_deflection_m", "m", "lower"),
                     ("max_bending_stress_mpa", "MPa", "none"), ("root_moment_nm", "N·m", "none"),
                     ("iterations", "", "none")],
        objectives=["mass_kg", "tip_deflection_m"], walltime="00:30:00",
    ),
    "truss_sizing": Product(
        name="truss_sizing", title="Minimum-weight sizing of a benchmark truss (optimiser + CalculiX)",
        solver="calculix", params=bench_truss.TrussParams, options=bench_truss.TrussOptions,
        build_args=_bench_build("bench-truss"),
        results=[bench_truss.RESULT, "design.json", "log.optimize", "log.ccx", "job*.out"],
        kpis=_truss_kpis, series=lambda res, options: {},
        kpi_columns=[("weight_lb", "lb", "lower"), ("max_displacement_in", "in", "lower"),
                     ("max_stress_ksi", "ksi", "none"), ("max_stress_ratio", "", "none"),
                     ("displacement_limit_in", "in", "none"), ("solver_check_diff_pct", "%", "none")],
        objectives=["weight_lb", "max_displacement_in"], walltime="00:30:00",
    ),
    "airfoil_flow": Product(
        name="airfoil_flow", title="Viscous transonic flow around the RAE 2822 (SU2), one solution",
        solver="su2", params=bench_airfoil_flow.AirfoilFlowParams, options=bench_airfoil_flow.AirfoilFlowOptions,
        build_args=_bench_build("bench-airfoil-flow"), results=bench_airfoil_flow.RESULTS,
        kpis=_airfoil_flow_kpis, series=lambda res, options: {},
        kpi_columns=[("drag_counts", "counts", "lower"), ("lift", "", "none"), ("moment_coefficient", "", "none"),
                     ("final_rms_density", "log10", "none"), ("angle_of_attack_deg", "deg", "none"),
                     ("iterations", "", "none")],
        objectives=["drag_counts"], walltime="04:00:00",
    ),
    "airfoil_shape_opt": Product(
        name="airfoil_shape_opt", title="Transonic airfoil drag minimisation, ADODG Case 2 (SU2 adjoint)",
        solver="su2", params=bench_airfoil_opt.AirfoilOptParams, options=bench_airfoil_opt.AirfoilOptOptions,
        build_args=_bench_build("bench-airfoil-opt"),
        results=[bench_airfoil_opt.RESULT, "baseline.json", "log.baseline", "log.verify", "opt/log.opt",
                 "opt/history_project.csv", "job*.out"],
        kpis=_airfoil_kpis, series=lambda res, options: {},
        kpi_columns=[("drag_ratio", "", "lower"), ("drag_counts", "counts", "lower"),
                     ("moment_coefficient", "", "none"), ("area_ratio", "", "none"),
                     ("baseline_drag_counts", "counts", "none"), ("angle_of_attack_deg", "deg", "none"),
                     ("opt_mesh_drag_ratio", "", "none")],
        objectives=["drag_ratio"], walltime="12:00:00",
    ),
    "bench_channel": Product(
        name="bench_channel", title="Laminar flow between parallel plates (2D)", solver="openfoam",
        params=bench_channel.ChannelParams, options=bench_channel.ChannelOptions,
        build_args=_bench_build("bench-channel"),
        results=[f"postProcessing/{k}" for k in _CHANNEL_FILES] + ["job*.out"],
        kpis=_channel_kpis, series=_channel_series,
        kpi_columns=[("pressure_drop_pa", "Pa", "lower"), ("mass_imbalance_pct", "%", "none"),
                     ("inflow_m3s", "m³/s", "none"), ("outflow_m3s", "m³/s", "none"),
                     ("iterations", "", "none")],
        objectives=["pressure_drop_pa"], walltime="00:30:00",
    ),
    "bench_cylinder": Product(
        name="bench_cylinder", title="2D laminar flow past a cylinder in a channel", solver="openfoam",
        params=bench_cylinder.CylinderParams, options=bench_cylinder.CylinderOptions,
        build_args=_bench_build("bench-cylinder"), meshers=("gmsh",),
        results=list(_CYL.values()) + ["log.checkMesh", "job*.out"],
        kpis=_cylinder_kpis, series=_cylinder_series,
        kpi_columns=[("Cd", "", "lower"), ("Cl", "", "none"), ("dp_front_rear_pa", "Pa", "none"),
                     ("drag_per_depth_n_m", "N/m", "lower"), ("cells", "", "none")],
        objectives=["Cd"], walltime="00:30:00",
    ),
}
