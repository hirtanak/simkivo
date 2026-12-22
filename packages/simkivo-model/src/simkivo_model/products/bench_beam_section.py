"""Bench product: cross-section sizing of a cantilever beam (OpenFOAM solidDisplacementFoam).

The same model as bench_beam (2D plane stress, fixed root, end load across the depth), with the
section as the design: breadth b and depth h (the side along the load). Two objectives that pull
apart: the mass (rho b h L) and the tip deflection; the root bending stress 6 P L / (b h^2) is
reported for a study constraint. Mass and stress are exact for this geometry (equilibrium and the
section); the deflection is the solver's.

Reference front (analytic, Timoshenko beam): delta = 4 P L^3 / (E b h^3) + P L / (k G b h),
k = 5/6, G = E / (2 (1 + nu)); the Pareto set takes the largest depth the limits allow.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from . import bench_beam

MAX_DEPTH_RATIO = 4.0  # h <= 4 b: deeper, narrow sections buckle sideways (not modelled)


class SectionParams(BaseModel):
    breadth_m: float = Field(0.015, gt=0, le=1, description="section breadth b, across the load [m]")
    depth_m: float = Field(0.015, gt=0, le=1,
                           description=f"section depth h, along the load [m]; at most {MAX_DEPTH_RATIO:g} x breadth")
    length_m: float = Field(0.2, gt=0, le=10, description="beam length [m]")
    tip_load_n: float = Field(750.0, gt=0, description="downward end load [N]")
    youngs_modulus_pa: float = Field(2.1e11, gt=0, description="Young's modulus [Pa]")
    poisson: float = Field(0.3, ge=0, lt=0.5, description="Poisson's ratio [-]")
    density_kg_m3: float = Field(7850.0, gt=0, description="material density [kg/m^3]")

    @model_validator(mode="after")
    def _slender_enough(self) -> SectionParams:
        if self.depth_m > MAX_DEPTH_RATIO * self.breadth_m * (1 + 1e-9):
            raise ValueError(f"depth_m must be at most {MAX_DEPTH_RATIO:g} x breadth_m "
                             "(deep narrow sections buckle sideways, which this model does not cover)")
        return self


class SectionOptions(bench_beam.BeamOptions):
    # 40 cells through the depth: tip deflection within 0.3 % of the mesh-converged value
    # (20 cells: 1.2 %; mesh study on UM890, 2026-12-22); about 70 s on 4 ranks
    cells_through_depth: int = Field(40, ge=2, le=40, title="Cells through the bending depth")


def as_beam(p: SectionParams) -> bench_beam.BeamParams:
    return bench_beam.BeamParams(length_m=p.length_m, width_m=p.breadth_m, thickness_m=p.depth_m,
                                 youngs_modulus_pa=p.youngs_modulus_pa, poisson=p.poisson,
                                 tip_load_n=p.tip_load_n, load_direction=bench_beam.LoadDirection.thickness)


def section(p: SectionParams) -> dict:
    """Exact quantities of the design (no solver needed)."""
    return {"mass_kg": p.density_kg_m3 * p.breadth_m * p.depth_m * p.length_m,
            "max_bending_stress_mpa": 6 * p.tip_load_n * p.length_m / (p.breadth_m * p.depth_m**2) / 1e6}


def reference_deflection(p: SectionParams) -> float:
    """Timoshenko cantilever tip deflection [m] (for the reference front, not shown to the model)."""
    b, h, L, E = p.breadth_m, p.depth_m, p.length_m, p.youngs_modulus_pa
    g = E / (2 * (1 + p.poisson))
    return 4 * p.tip_load_n * L**3 / (E * b * h**3) + p.tip_load_n * L / (5 / 6 * g * b * h)


def write_case(out: Path, p: SectionParams, o: SectionOptions) -> dict:
    info = bench_beam.write_case(out, as_beam(p), o)
    (out / "params.json").write_text(p.model_dump_json(indent=2))  # the section, for the KPIs
    info["estimates"] = section(p)
    return info


RESULT = bench_beam.RESULT


def kpis(tip_text: str, p: SectionParams, converged: str | None = None) -> dict:
    out = bench_beam.kpis(tip_text, as_beam(p), converged)
    if not out:
        return {}
    return {"tip_deflection_m": out["tip_deflection_m"], **section(p),
            "root_moment_nm": out["root_moment_nm"], "iterations": out["iterations"],
            **({"converged": out["converged"]} if "converged" in out else {})}


def series(tip_text: str, p: SectionParams) -> dict:
    return bench_beam.series(tip_text, as_beam(p))
