"""Bench product: laminar flow between parallel plates (2D, OpenFOAM simpleFoam).

x along the flow (inlet at x=0), y across the gap, z = the plate depth (out of plane, one cell).
Uniform inlet velocity from the flow rate, zero gauge pressure at the outlet, no-slip plates.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from ..foam_dict import allrun, solve, write


class ChannelParams(BaseModel):
    gap_m: float = Field(0.002, gt=0, le=1, description="distance between the plates [m]")
    length_m: float = Field(0.2, gt=0, le=100, description="channel length in the flow direction [m]")
    depth_m: float = Field(0.1, gt=0, le=100, description="plate depth across the flow (out of plane) [m]")
    flow_rate_m3s: float = Field(1e-5, gt=0, description="volumetric flow rate through the channel [m^3/s]")
    kinematic_viscosity_m2s: float = Field(1.5e-5, gt=0, description="kinematic viscosity [m^2/s]")
    density_kgm3: float = Field(1.2, gt=0, description="density [kg/m^3]")
    section_1_m: float = Field(0.05, ge=0, description="first evaluation section, distance from the inlet [m]")
    section_2_m: float = Field(0.15, ge=0, description="second evaluation section, distance from the inlet [m]")

    @model_validator(mode="after")
    def _sections(self):
        for s in (self.section_1_m, self.section_2_m):
            if not 0 < s < self.length_m:
                raise ValueError(f"evaluation sections must lie inside the channel (0 < x < {self.length_m} m)")
        return self


class ChannelOptions(BaseModel):
    cells_across_gap: int = Field(20, ge=4, le=80, title="Cells across the gap")
    cell_aspect: float = Field(4.0, ge=1, le=20, title="Cell length / cell height")
    max_iterations: int = Field(5000, ge=100, le=100000, title="Iteration limit")


def estimates(p: ChannelParams) -> dict:
    u = p.flow_rate_m3s / (p.gap_m * p.depth_m)
    return {"mean_velocity_ms": u, "reynolds_gap": u * p.gap_m / p.kinematic_viscosity_m2s}


def write_case(out: Path, p: ChannelParams, o: ChannelOptions) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    ny = o.cells_across_gap
    nx = max(10, round(p.length_m / (p.gap_m / ny * o.cell_aspect)))
    u = p.flow_rate_m3s / (p.gap_m * p.depth_m)
    L, h, d = p.length_m, p.gap_m, p.depth_m
    write(out, "system/blockMeshDict", f"""
scale 1;
vertices ((0 0 0) ({L} 0 0) ({L} {h} 0) (0 {h} 0) (0 0 {d}) ({L} 0 {d}) ({L} {h} {d}) (0 {h} {d}));
blocks (hex (0 1 2 3 4 5 6 7) ({nx} {ny} 1) simpleGrading (1 1 1));
boundary
(
    inlet {{ type patch; faces ((0 4 7 3)); }}
    outlet {{ type patch; faces ((1 2 6 5)); }}
    plates {{ type wall; faces ((3 7 6 2) (4 0 1 5)); }}
    frontAndBack {{ type empty; faces ((0 3 2 1) (4 5 6 7)); }}
);
""")
    write(out, "0/U", f"""
dimensions [0 1 -1 0 0 0 0];
internalField uniform ({u:.9g} 0 0);
boundaryField
{{
    inlet {{ type fixedValue; value uniform ({u:.9g} 0 0); }}
    outlet {{ type zeroGradient; }}
    plates {{ type noSlip; }}
    frontAndBack {{ type empty; }}
}}
""", cls="volVectorField")
    write(out, "0/p", """
dimensions [0 2 -2 0 0 0 0];
internalField uniform 0;
boundaryField
{
    inlet { type zeroGradient; }
    outlet { type fixedValue; value uniform 0; }
    plates { type zeroGradient; }
    frontAndBack { type empty; }
}
""", cls="volScalarField")
    write(out, "constant/transportProperties", f"transportModel Newtonian;\nnu {p.kinematic_viscosity_m2s:.9g};\n")
    write(out, "constant/turbulenceProperties", "simulationType laminar;\n")
    sections = "".join(f"""
    section{i}
    {{
        type surfaceFieldValue; libs (fieldFunctionObjects); writeControl timeStep; writeInterval 1;
        log false; writeFields false; regionType sampledSurface; name section{i};
        sampledSurfaceDict {{ type cuttingPlane; point ({x:.9g} 0 0); normal (1 0 0); interpolate false; }}
        operation areaAverage; fields (p);
    }}""" for i, x in ((1, p.section_1_m), (2, p.section_2_m)))
    flux = "".join(f"""
    flow_{n}
    {{
        type surfaceFieldValue; libs (fieldFunctionObjects); writeControl timeStep; writeInterval 1;
        log false; writeFields false; regionType patch; name {n}; operation sum; fields (phi);
    }}""" for n in ("inlet", "outlet"))
    write(out, "system/controlDict", f"""
application simpleFoam;
startFrom startTime; startTime 0; stopAt endTime; endTime {o.max_iterations}; deltaT 1;
writeControl timeStep; writeInterval {o.max_iterations}; purgeWrite 0;
writeFormat ascii; writePrecision 10; writeCompression off; timeFormat general; timePrecision 8;
runTimeModifiable false;
functions
{{{sections}{flux}
}}
""")
    write(out, "system/fvSchemes", """
ddtSchemes { default steadyState; }
gradSchemes { default Gauss linear; }
divSchemes { default none; div(phi,U) bounded Gauss linearUpwind grad(U); div((nuEff*dev2(T(grad(U))))) Gauss linear; }
laplacianSchemes { default Gauss linear corrected; }
interpolationSchemes { default linear; }
snGradSchemes { default corrected; }
""")
    write(out, "system/fvSolution", """
solvers
{
    p { solver GAMG; smoother GaussSeidel; tolerance 1e-10; relTol 0.05; }
    U { solver smoothSolver; smoother symGaussSeidel; tolerance 1e-10; relTol 0.1; }
}
SIMPLE { nNonOrthogonalCorrectors 0; consistent yes; residualControl { p 1e-8; U 1e-9; } }
relaxationFactors { equations { U 0.9; ".*" 0.9; } }
""")
    write(out, "system/decomposeParDict", "numberOfSubdomains 1;\nmethod simple;\ncoeffs { n (1 1 1); }\n")
    allrun(out, """
runApplication blockMesh
foamDictionary -entry coeffs/n -set "($NP 1 1)" system/decomposeParDict >/dev/null 2>&1
""" + solve("simpleFoam"))
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "openfoam", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_case.sh",
            "cells": nx * ny, "estimates": estimates(p)}


def _last(text: str) -> list[float]:
    rows = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    return [float(x) for x in rows[-1].split()] if rows else []


def kpis(files: dict[str, str], p: ChannelParams) -> dict:
    """files: section1, section2, flow_inlet, flow_outlet (surfaceFieldValue.dat texts).
    Pressures are kinematic in simpleFoam: multiplied by the density."""
    s1, s2 = _last(files.get("section1", "")), _last(files.get("section2", ""))
    fin, fout = _last(files.get("flow_inlet", "")), _last(files.get("flow_outlet", ""))
    if not (s1 and s2):
        return {}
    out = {"iterations": int(s1[0]),
           "pressure_section_1_pa": s1[1] * p.density_kgm3, "pressure_section_2_pa": s2[1] * p.density_kgm3,
           "pressure_drop_pa": (s1[1] - s2[1]) * p.density_kgm3}
    if fin and fout:
        q_in, q_out = -fin[1], fout[1]
        out |= {"inflow_m3s": q_in, "outflow_m3s": q_out,
                "mass_imbalance_pct": 100 * (q_in - q_out) / q_in if q_in else None}
    return out


def series(files: dict[str, str], p: ChannelParams) -> dict:
    def rows(t):
        return [[float(x) for x in ln.split()] for ln in t.splitlines() if ln.strip() and not ln.startswith("#")]
    r1, r2 = rows(files.get("section1", "")), rows(files.get("section2", ""))
    n = min(len(r1), len(r2))
    return {"iteration": [r1[i][0] for i in range(n)],
            "pressure_drop_pa": [(r1[i][1] - r2[i][1]) * p.density_kgm3 for i in range(n)]}
