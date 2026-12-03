"""Long transient DDES of the OpenFOAM motorBike (run by solvers/openfoam/run_motorbike_les.sh)."""

from __future__ import annotations

import shlex
from pathlib import Path

from pydantic import BaseModel, Field, model_validator


class LesParams(BaseModel):
    end_time: float = Field(10.0, gt=0, le=60, title="Physical time (s)")
    max_co: float = Field(1.0, gt=0, le=5, title="Max Courant number",
                          description="sets the adaptive time step")
    frame_dt: float = Field(0.05, gt=0, title="Animation frame interval (s)")
    avg_start: float = Field(2.0, ge=0, title="Start of time averaging (s)",
                             description="skip the start-up transient")
    checkpoint_dt: float = Field(0.5, gt=0, title="Checkpoint interval (s)")
    steady_iterations: int = Field(300, ge=50, le=5000, title="Steady initialisation iterations")
    surface_levels: tuple[int, int] = Field((6, 7), title="Surface refinement levels (min, max)")
    box_level: int = Field(4, ge=2, le=7, title="Wake box refinement level")
    q_iso: float = Field(1000.0, gt=0, title="Q-criterion iso value for vortex surfaces")

    @model_validator(mode="after")
    def _times(self) -> LesParams:
        if self.avg_start >= self.end_time:
            raise ValueError("avg_start must be before end_time")
        if self.end_time / self.frame_dt > 1000:
            raise ValueError("more than 1000 animation frames; increase frame_dt")
        return self


def write_case(out: Path, p: LesParams) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    env = {
        "LES_END_TIME": f"{p.end_time:g}", "LES_MAX_CO": f"{p.max_co:g}",
        "LES_FRAME_DT": f"{p.frame_dt:g}", "LES_AVG_START": f"{p.avg_start:g}",
        "LES_CHECKPOINT_DT": f"{p.checkpoint_dt:g}", "LES_STEADY_ITERS": str(p.steady_iterations),
        "LES_SURFACE_LEVELS": f"({p.surface_levels[0]} {p.surface_levels[1]})",
        "LES_BOX_LEVEL": str(p.box_level), "LES_Q_ISO": f"{p.q_iso:g}",
    }
    (out / "case.env").write_text("".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items()))
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "openfoam", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_motorbike_les.sh",
            "frames": round(p.end_time / p.frame_dt)}
