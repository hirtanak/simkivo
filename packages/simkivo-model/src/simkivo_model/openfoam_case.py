"""External-aero case generation on top of the OpenFOAM motorBike tutorial.

The tutorial (snappyHexMesh + simpleFoam kOmegaSST, moving ground) is the validated template;
a case is the body surface plus a small `case.env` of overrides, applied on the cluster by
solvers/openfoam/run_external_aero.sh. This keeps cases tiny and OpenFOAM-version agnostic.
"""

from __future__ import annotations

import shlex
from pathlib import Path

from pydantic import BaseModel, Field


class ExternalAeroSetup(BaseModel):
    velocity: float = Field(40.0, gt=0, description="free-stream / ground speed [m/s]")
    aref: float = Field(gt=0, description="reference (frontal) area [m^2]")
    lref: float = Field(gt=0, description="reference length [m]")
    cofr: tuple[float, float, float] = (0.0, 0.0, 0.0)
    refine_min: tuple[float, float, float] = (-0.5, -0.6, 0.0)
    refine_max: tuple[float, float, float] = (3.0, 0.6, 0.8)
    # motorBike defaults (5 6)/4 are sized for a 2 m body; ~0.3 m tall bodies need one level more
    surface_levels: tuple[int, int] = (6, 7)
    box_level: int = Field(5, ge=0)
    iterations: int = Field(300, ge=1)
    # the last N iterations averaged into pMean (fieldAverage): the steady solution keeps moving
    # by a few percent from one iteration to the next, the average does much less; 0 = off
    average_iterations: int = Field(0, ge=0)
    # Body built on the cluster from the tutorial bike instead of a supplied surface
    base: str | None = Field(None, description="'motorbike-tutorial' or None")
    drop_groups: list[str] = Field(default_factory=list)
    add_parts: list[str] = Field(default_factory=list, description="OBJ files in triSurface")
    region_levels: dict[str, tuple[int, int]] = Field(default_factory=dict)
    part_forces: dict[str, str] = Field(default_factory=dict, description="name -> patch regex")


def _vec(v) -> str:
    return "(" + " ".join(f"{x:g}" for x in v) + ")"


def write_case(out_dir: str | Path, body_obj: str | Path | None, setup: ExternalAeroSetup,
               parts: dict[str, str | Path] | None = None) -> Path:
    """Write a case. `body_obj` is the full body, or None with setup.base set; `parts` are
    extra OBJ files (name -> path) copied into constant/triSurface for the cluster to merge."""
    out = Path(out_dir)
    tri = out / "constant" / "triSurface"
    tri.mkdir(parents=True, exist_ok=True)
    # The tutorial dictionaries refer to the surface as motorBike.obj / motorBikeGroup.
    if body_obj is not None:
        (tri / "motorBike.obj").write_bytes(Path(body_obj).read_bytes())
    elif setup.base is None:
        raise ValueError("either a body surface or setup.base is required")
    for name, src in (parts or {}).items():
        (tri / name).write_bytes(Path(src).read_bytes())
    env = {
        "AERO_U": f"{setup.velocity:g}",
        "AERO_AREF": f"{setup.aref:.6g}",
        "AERO_LREF": f"{setup.lref:.6g}",
        "AERO_COFR": _vec(setup.cofr),
        "AERO_BOX_MIN": _vec(setup.refine_min),
        "AERO_BOX_MAX": _vec(setup.refine_max),
        "AERO_LEVELS": _vec(setup.surface_levels),
        "AERO_BOX_LEVEL": str(setup.box_level),
        "AERO_ITERS": str(setup.iterations),
    }
    if setup.average_iterations:
        env["AERO_AVG_ITERS"] = str(min(setup.average_iterations, setup.iterations))
    if setup.base:
        env |= {"AERO_BASE": setup.base, "AERO_DROP_GROUPS": " ".join(setup.drop_groups),
                "AERO_ADD_PARTS": " ".join(setup.add_parts)}
    if setup.region_levels:
        env["AERO_REGION_LEVELS"] = " ".join(f"{g}={a},{b}" for g, (a, b) in setup.region_levels.items())
    if setup.part_forces:
        env["AERO_PART_FORCES"] = " ".join(f"{n}:{rx}" for n, rx in setup.part_forces.items())
    (out / "case.env").write_text("".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items()))
    (out / "setup.json").write_text(setup.model_dump_json(indent=2))
    return out
