"""Water dumped on the OpenFOAM motorBike: interFoam VOF with interface-adaptive refinement
(run by solvers/openfoam/run_motorbike_splash.sh). Frame: x downstream, z up, ground z=0."""

from __future__ import annotations

import shlex
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

BIKE_TOP_Z = 1.352  # helmet top in the tutorial geometry [m]


class SplashParams(BaseModel):
    end_time: float = Field(2.0, gt=0, le=10, title="Physical time (s)")
    frame_dt: float = Field(0.02, gt=0, title="Animation frame interval (s)")
    drop_height: float = Field(1.5, gt=0, le=1.95, title="Bottom of the water block (m)",
                               description="the bike is 1.35 m tall; the domain is 2 m high")
    water_depth: float = Field(0.25, gt=0.02, le=0.45, title="Water block thickness (m)")
    water_start: float = Field(0.0, ge=-0.9, le=2.5, title="Water block front x (m)")
    water_length: float = Field(2.0, gt=0.1, le=3.9, title="Water block length (m)")
    max_refinement: int = Field(4, ge=1, le=5, title="Interface refinement levels")
    max_cells: int = Field(2_000_000, ge=100_000, le=5_000_000, title="Cell limit")

    @model_validator(mode="after")
    def _fits(self) -> SplashParams:
        if self.drop_height < BIKE_TOP_Z + 0.02:
            raise ValueError(f"the water must start above the rider ({BIKE_TOP_Z} m)")
        if self.drop_height + self.water_depth > 2.0:
            raise ValueError("the water block must stay below the domain top (2 m)")
        if self.water_start + self.water_length > 3.0:
            raise ValueError("the water block must end before x = 3 m (domain outlet)")
        if self.end_time / self.frame_dt > 500:
            raise ValueError("more than 500 frames; increase frame_dt")
        return self


def write_case(out: Path, p: SplashParams) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    x0, x1 = p.water_start, p.water_start + p.water_length
    z0, z1 = p.drop_height, p.drop_height + p.water_depth
    env = {
        "SPLASH_END_TIME": f"{p.end_time:g}", "SPLASH_FRAME_DT": f"{p.frame_dt:g}",
        "SPLASH_BOX": f"({x0:g} -0.5 {z0:g}) ({x1:g} 0.5 {z1:g})",
        "SPLASH_MAX_REFINEMENT": str(p.max_refinement), "SPLASH_MAX_CELLS": str(p.max_cells),
    }
    (out / "case.env").write_text("".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items()))
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "openfoam", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_motorbike_splash.sh",
            "water_volume_m3": round(p.water_length * 1.0 * p.water_depth, 4)}
