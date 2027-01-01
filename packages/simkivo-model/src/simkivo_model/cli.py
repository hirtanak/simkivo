"""simkivo-model: build solver-ready cases from product parameters (JSON in, case dir out).

    simkivo-model crashbox -o runs/cb1 --params '{"thickness": 2.0, "beads": [{"z": 170}]}'
    simkivo-model ahmed -o runs/a35 --params '{"slant_angle": 35}' --iterations 400
    simkivo-model motorbike-screen -o runs/s1 --params '{"length": 0.25, "rake_deg": 35}'
    simkivo-model motorbike-les -o runs/les --params '{"end_time": 10}'
    simkivo-model schema crashbox        # JSON schema (for LLM tools / UI forms)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
from pathlib import Path

from pydantic import ValidationError

from . import meshers
from .meshers import load_mesher, mesh_step_shell
from .opencourant_deck import ImpactLoad, RunControl, write_deck
from .openfoam_case import ExternalAeroSetup, write_case
from .products import (
    ahmed,
    bench_airfoil_flow,
    bench_airfoil_opt,
    bench_beam,
    bench_beam_section,
    bench_channel,
    bench_cylinder,
    bench_truss,
    crashbox,
    motorbike_les,
    motorbike_screen,
    motorbike_splash,
)

PRODUCTS = {"crashbox": crashbox.CrashBoxParams, "ahmed": ahmed.AhmedParams,
            "motorbike-screen": motorbike_screen.ScreenParams,
            "motorbike-les": motorbike_les.LesParams,
            "motorbike-splash": motorbike_splash.SplashParams,
            "bench-beam": bench_beam.BeamParams, "bench-channel": bench_channel.ChannelParams,
            "bench-cylinder": bench_cylinder.CylinderParams,
            "bench-beam-section": bench_beam_section.SectionParams, "bench-truss": bench_truss.TrussParams,
            "bench-airfoil-opt": bench_airfoil_opt.AirfoilOptParams,
            "bench-airfoil-flow": bench_airfoil_flow.AirfoilFlowParams}

# LLM-bench products: (module, params, options); built with --params / --options JSON
BENCH = {"bench-beam": (bench_beam, bench_beam.BeamParams, bench_beam.BeamOptions),
         "bench-channel": (bench_channel, bench_channel.ChannelParams, bench_channel.ChannelOptions),
         "bench-cylinder": (bench_cylinder, bench_cylinder.CylinderParams, bench_cylinder.CylinderOptions),
         "bench-beam-section": (bench_beam_section, bench_beam_section.SectionParams,
                                bench_beam_section.SectionOptions),
         "bench-truss": (bench_truss, bench_truss.TrussParams, bench_truss.TrussOptions),
         "bench-airfoil-opt": (bench_airfoil_opt, bench_airfoil_opt.AirfoilOptParams,
                               bench_airfoil_opt.AirfoilOptOptions),
         "bench-airfoil-flow": (bench_airfoil_flow, bench_airfoil_flow.AirfoilFlowParams,
                                bench_airfoil_flow.AirfoilFlowOptions)}

# Per-part force coefficients reported for every motorBike case (patch regexes)
MOTORBIKE_PARTS = {"rider": "motorBike_rider-.*", "helmet": "motorBike_rider-(helmet|visor).*"}


def provenance(case: Path, mesher: str | None) -> dict:
    """What the case was built with and a hash of its files, to tell later whether another build is the
    same. The hash leaves out the CAD file, which carries the time."""
    names = ["simkivo-model", "cadquery", "cadquery-ocp", *(["simkivo-gmsh"] if mesher == "gmsh" else [])]
    h = hashlib.sha256()
    for f in sorted(p for p in case.rglob("*") if p.is_file() and p.suffix != ".step"):
        h.update(str(f.relative_to(case)).encode() + b"\0" + f.read_bytes())
    return {"versions": {n: meshers.installed(n) for n in names} | {"python": platform.python_version()},
            "platform": f"{platform.system()} {platform.machine()}", "case_sha256": h.hexdigest()}


def build_crashbox(out: Path, params: dict, size: float, load: dict, run: dict,
                   mesher: str = meshers.DEFAULT) -> dict:
    p = crashbox.CrashBoxParams.model_validate(params)
    out.mkdir(parents=True, exist_ok=True)
    load_mesher(mesher)  # before CadQuery, which the export loads
    crashbox.export(p, str(out / "midsurface.step"))
    mesh, mesh_info = mesh_step_shell(out / "midsurface.step", size, mesher)
    starter, engine = write_deck(out, "CRASHBOX", mesh, p.thickness,
                                 load=ImpactLoad.model_validate(load),
                                 run=RunControl.model_validate(run))
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "opencourant", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/opencourant/run.sh CRASHBOX_0000.rad",
            "files": [starter.name, engine.name], "mesh": mesh.quality(), **mesh_info}


def build_ahmed(out: Path, params: dict, iterations: int, velocity: float) -> dict:
    p = ahmed.AhmedParams.model_validate(params)
    out.mkdir(parents=True, exist_ok=True)
    info = ahmed.export_obj(p, out / "body.obj")
    ahmed.export_step(p, out / "body.step")
    setup = ExternalAeroSetup(velocity=velocity, aref=p.frontal_area_m2, lref=p.length / 1000,
                              cofr=(p.length / 2000, 0, 0), iterations=iterations)
    write_case(out, out / "body.obj", setup)
    (out / "body.obj").unlink()
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "openfoam", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_external_aero.sh",
            "surface": info, "setup": setup.model_dump()}


def build_motorbike_screen(out: Path, params: dict, iterations: int, velocity: float,
                           average_iterations: int = 0) -> dict:
    p = motorbike_screen.ScreenParams.model_validate(params)
    out.mkdir(parents=True, exist_ok=True)
    common = {
        "velocity": velocity, "aref": 0.75, "lref": 1.42, "cofr": (0.72, 0, 0),  # tutorial references
        "refine_min": (-1.0, -0.7, 0.0), "refine_max": (8.0, 0.7, 2.5),
        "surface_levels": (5, 6), "box_level": 4, "iterations": iterations, "base": "motorbike-tutorial",
        "average_iterations": average_iterations,
    }
    if p.stock:
        stock = motorbike_screen.REPLACED_GROUPS
        setup = ExternalAeroSetup(
            **common, region_levels={g: (6, 7) for g in stock},
            part_forces={"screen": "motorBike_windshield.*", **MOTORBIKE_PARTS})
        write_case(out, None, setup)
        info = {"stock": True}
    else:
        info = motorbike_screen.export_obj(p, out / "screen.obj")
        motorbike_screen.solid(p).val().exportStep(str(out / "screen.step"))
        setup = ExternalAeroSetup(
            **common, drop_groups=list(motorbike_screen.REPLACED_GROUPS), add_parts=["screen.obj"],
            region_levels={motorbike_screen.GROUP: (6, 7)},
            part_forces={"screen": f"motorBike_{motorbike_screen.GROUP}", **MOTORBIKE_PARTS})
        write_case(out, None, setup, parts={"screen.obj": out / "screen.obj"})
        (out / "screen.obj").unlink()
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "openfoam", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_external_aero.sh",
            "screen": info, "setup": setup.model_dump()}


def build_motorbike_les(out: Path, params: dict) -> dict:
    return motorbike_les.write_case(out, motorbike_les.LesParams.model_validate(params))


def build_motorbike_splash(out: Path, params: dict) -> dict:
    return motorbike_splash.write_case(out, motorbike_splash.SplashParams.model_validate(params))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="simkivo-model")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("schema", help="print the JSON schema of a product's parameters")
    s.add_argument("product", choices=PRODUCTS)
    c = sub.add_parser("crashbox")
    c.add_argument("-o", "--out", required=True)
    c.add_argument("--params", default="{}", help="JSON (or @file.json)")
    c.add_argument("--size", type=float, default=5.0, help="element size [mm]")
    c.add_argument("--mesher", choices=("meshnavo", "gmsh"), default=meshers.DEFAULT,
                   help="gmsh needs the GPL package simkivo-gmsh")
    c.add_argument("--load", default="{}", help='JSON, e.g. {"mass_kg": 50, "velocity_ms": 10}')
    c.add_argument("--run", default="{}", help='JSON, e.g. {"end_time_ms": 20}')
    h = sub.add_parser("ahmed")
    h.add_argument("-o", "--out", required=True)
    h.add_argument("--params", default="{}")
    h.add_argument("--iterations", type=int, default=400)
    h.add_argument("--velocity", type=float, default=40.0)
    m = sub.add_parser("motorbike-screen")
    m.add_argument("-o", "--out", required=True)
    m.add_argument("--params", default="{}")
    m.add_argument("--iterations", type=int, default=500)
    m.add_argument("--velocity", type=float, default=20.0)
    m.add_argument("--average-iterations", type=int, default=0,
                   help="average the surface pressure over the last N iterations (pMean)")
    les = sub.add_parser("motorbike-les")
    les.add_argument("-o", "--out", required=True)
    les.add_argument("--params", default="{}")
    sp = sub.add_parser("motorbike-splash")
    sp.add_argument("-o", "--out", required=True)
    sp.add_argument("--params", default="{}")
    for name in BENCH:
        b = sub.add_parser(name)
        b.add_argument("-o", "--out", required=True)
        b.add_argument("--params", default="{}")
        b.add_argument("--options", default="{}")
    a = ap.parse_args(argv)

    def js(v: str) -> dict:
        return json.loads(Path(v[1:]).read_text() if v.startswith("@") else v)

    try:
        if a.cmd == "schema":
            print(json.dumps(PRODUCTS[a.product].model_json_schema(), indent=2))
            return
        if a.cmd == "crashbox":
            res = build_crashbox(Path(a.out), js(a.params), a.size, js(a.load), js(a.run), a.mesher)
        elif a.cmd == "ahmed":
            res = build_ahmed(Path(a.out), js(a.params), a.iterations, a.velocity)
        elif a.cmd == "motorbike-screen":
            res = build_motorbike_screen(Path(a.out), js(a.params), a.iterations, a.velocity,
                                         a.average_iterations)
        elif a.cmd in BENCH:
            mod, params, options = BENCH[a.cmd]
            res = mod.write_case(Path(a.out), params.model_validate(js(a.params)),
                                 options.model_validate(js(a.options)))
        elif a.cmd == "motorbike-les":
            res = build_motorbike_les(Path(a.out), js(a.params))
        else:
            res = build_motorbike_splash(Path(a.out), js(a.params))
    except (ValidationError, ValueError) as e:
        sys.exit(f"error: {e}")
    res["provenance"] = provenance(Path(a.out), res.get("mesher"))
    print(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    main()
