"""Product catalogue: how to build a case, which files to bring back, how to read KPIs."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator
from simkivo_model import kpi
from simkivo_model.opencourant_deck import ImpactLoad, RunControl
from simkivo_model.products import bench_beam, bench_channel, bench_cylinder
from simkivo_model.products.ahmed import AhmedParams
from simkivo_model.products.crashbox import CrashBoxParams
from simkivo_model.products.motorbike_les import LesParams
from simkivo_model.products.motorbike_screen import ScreenParams
from simkivo_model.products.motorbike_screen import solid as screen_solid
from simkivo_model.products.motorbike_splash import SplashParams

from . import results


class CrashOptions(BaseModel):
    element_size_mm: float = Field(5.0, gt=0.5, le=20, title="Element size (mm)")
    load: ImpactLoad = Field(default_factory=ImpactLoad, title="Impact load")
    run: RunControl = Field(default_factory=RunControl, title="Run control")


class AeroOptions(BaseModel):
    iterations: int = Field(400, ge=10, le=20000, title="Solver iterations")
    velocity_ms: float = Field(40.0, gt=0, title="Free-stream speed (m/s)")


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
    # default objectives for studies and ranking, most important first (keys of kpi_columns)
    objectives: list[str] = field(default_factory=list)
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

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name, "title": self.title, "solver": self.solver,
            "params_schema": self.params.model_json_schema(),
            "options_schema": self.options.model_json_schema(),
            "defaults": {"params": self.params().model_dump(), "options": self.options().model_dump()},
            "kpi_columns": [{"key": k, "unit": u, "better": b} for k, u, b in self.kpi_columns],
            "objectives": self.objectives, "walltime": self.walltime, "resumable": self.resumable,
            "surface_field": self.field is not None and self.field_parts is not None,
        }

    @property
    def better(self) -> dict[str, str]:
        return {k: b for k, _, b in self.kpi_columns}


def _read(path: Path) -> str:
    return path.read_text(errors="replace") if path.exists() else ""


# --- crash box -------------------------------------------------------------------------

def _crash_build(out: Path, params: dict, options: dict) -> list[str]:
    o = CrashOptions.model_validate(options)
    return ["crashbox", "-o", str(out), "--params", json.dumps(params),
            "--size", str(o.element_size_mm), "--load", o.load.model_dump_json(),
            "--run", o.run.model_dump_json()]


def _crash_kpis(res: Path, options: dict, params: dict | None = None) -> dict:
    o = CrashOptions.model_validate(options)
    out = kpi.engine_status(_read(res / "CRASHBOX_0001.out"))
    th = _read(res / "CRASHBOXT01.csv")
    if th:
        out |= kpi.crash_kpis(th, o.load.mass_kg, o.load.velocity_ms)
    return out


def _crash_series(res: Path, options: dict) -> dict:
    o = CrashOptions.model_validate(options)
    th = _read(res / "CRASHBOXT01.csv")
    return kpi.crash_series(th, o.load.mass_kg, o.load.velocity_ms) if th else {}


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
        results=["CRASHBOXT01.csv", "CRASHBOX_0000.out", "CRASHBOX_0001.out",
                 "CRASHBOXA[0-9][0-9][0-9].vtk", "job*.out"],
        kpis=_crash_kpis, series=_crash_series,
        kpi_columns=[("absorbed_energy_J", "J", "higher"), ("max_crush_mm", "mm", "lower"),
                     ("peak_force_kN", "kN", "lower"), ("mean_force_kN", "kN", "higher"),
                     ("crush_force_efficiency", "", "higher")],
        objectives=["absorbed_energy_J", "peak_force_kN"],
    ),
    "ahmed": Product(
        name="ahmed", title="Ahmed body (external aero)", solver="openfoam",
        params=AhmedParams, options=AeroOptions, build_args=_aero_build,
        results=[_COEFF, "log.checkMesh", "VTK", "job*.out"],
        kpis=_aero_kpis, series=_aero_series, meshes=_aero_meshes,
        kpi_columns=[("Cd", "", "lower"), ("Cl", "", "lower"), ("cells", "", "none"),
                     ("iterations", "", "none")],
        objectives=["Cd", "Cl"],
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
        objectives=["Cd", "Cd_helmet"],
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
        build_args=_bench_build("bench-cylinder"),
        results=list(_CYL.values()) + ["log.checkMesh", "job*.out"],
        kpis=_cylinder_kpis, series=_cylinder_series,
        kpi_columns=[("Cd", "", "lower"), ("Cl", "", "none"), ("dp_front_rear_pa", "Pa", "none"),
                     ("drag_per_depth_n_m", "N/m", "lower"), ("cells", "", "none")],
        objectives=["Cd"], walltime="00:30:00",
    ),
}
