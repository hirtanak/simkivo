"""Bench product: cantilever beam with an end load (linear elastic, OpenFOAM solidDisplacementFoam).

2D plane-stress model of the bending plane: x along the beam, y through the bending depth (the
cross-section side along the load), z = the other side (out of plane). The free end carries a
uniform traction whose resultant is the load; the root is fully fixed.

The solver gives the displacement. The root reaction and moment come from static equilibrium of
the applied load: in thin bending the shear stress of this finite-volume solver is the small
difference of two large gradients and its patch integral is not conservative (4517 N for 750 N).
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field

from ..foam_dict import allrun, solve, vec, write


class LoadDirection(str, Enum):
    thickness = "thickness"
    width = "width"
    axial = "axial"


class BeamParams(BaseModel):
    length_m: float = Field(1.0, gt=0, le=100, description="beam length from the fixed end to the free end [m]")
    width_m: float = Field(0.05, gt=0, le=10, description="cross-section width (the larger side) [m]")
    thickness_m: float = Field(0.01, gt=0, le=10, description="cross-section thickness (the smaller side) [m]")
    youngs_modulus_pa: float = Field(2.0e11, gt=0, description="Young's modulus [Pa]")
    poisson: float = Field(0.3, ge=0, lt=0.5, description="Poisson's ratio [-]")
    tip_load_n: float = Field(1000.0, description="point load at the free end [N]")
    load_direction: LoadDirection = Field(
        LoadDirection.width,
        description="direction of the end load: 'thickness' bends about the thin side (along the "
                    "thickness), 'width' along the width, 'axial' pulls along the beam")


class BeamOptions(BaseModel):
    cells_through_depth: int = Field(20, ge=2, le=40, title="Cells through the bending depth")
    max_iterations: int = Field(400000, ge=100, le=2000000, title="Iteration limit")
    # the segregated solver converges slowly in bending: it stops when the D residual is this small
    residual: float = Field(1e-8, gt=0, le=1e-4, title="Convergence residual")


# more ranks than this many cells each gain little: the iterations are tiny
CELLS_PER_RANK = 1000


def geometry(p: BeamParams) -> tuple[float, float]:
    """(bending depth along y, out-of-plane size along z)."""
    if p.load_direction == LoadDirection.width:
        return p.width_m, p.thickness_m
    return p.thickness_m, p.width_m


def estimates(p: BeamParams) -> dict:
    """Engineering estimates shown before the run (not the solver result)."""
    h, b = geometry(p)
    if p.load_direction == LoadDirection.axial:
        return {"axial_stress_pa": p.tip_load_n / (h * b)}
    inertia = b * h**3 / 12
    return {"second_moment_m4": inertia, "root_bending_moment_nm": p.tip_load_n * p.length_m}


def write_case(out: Path, p: BeamParams, o: BeamOptions) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    h, b = geometry(p)
    ny = o.cells_through_depth
    nx = max(4, round(p.length_m / h * ny))
    t = p.tip_load_n / (h * b)
    traction = (t, 0, 0) if p.load_direction == LoadDirection.axial else (0, -t, 0)
    write(out, "system/blockMeshDict", f"""
scale 1;
vertices ((0 0 0) ({p.length_m} 0 0) ({p.length_m} {h} 0) (0 {h} 0)
          (0 0 {b}) ({p.length_m} 0 {b}) ({p.length_m} {h} {b}) (0 {h} {b}));
blocks (hex (0 1 2 3 4 5 6 7) ({nx} {ny} 1) simpleGrading (1 1 1));
boundary
(
    fixedEnd {{ type patch; faces ((0 4 7 3)); }}
    tractionEnd {{ type patch; faces ((1 2 6 5)); }}
    topSurface {{ type patch; faces ((3 7 6 2)); }}
    bottomSurface {{ type patch; faces ((4 0 1 5)); }}
    frontAndBack {{ type empty; faces ((0 3 2 1) (4 5 6 7)); }}
);
""")
    free = "type tractionDisplacement; traction uniform (0 0 0); pressure uniform 0; value uniform (0 0 0);"
    write(out, "0/D", f"""
dimensions [0 1 0 0 0 0 0];
internalField uniform (0 0 0);
boundaryField
{{
    fixedEnd {{ type fixedValue; value uniform (0 0 0); }}
    tractionEnd {{ type tractionDisplacement; traction uniform {vec(traction)}; pressure uniform 0; value uniform (0 0 0); }}
    topSurface {{ {free} }}
    bottomSurface {{ {free} }}
    frontAndBack {{ type empty; }}
}}
""", cls="volVectorField")
    write(out, "constant/mechanicalProperties", f"""
rho {{ type uniform; value 7850; }}
nu {{ type uniform; value {p.poisson}; }}
E {{ type uniform; value {p.youngs_modulus_pa:.9g}; }}
planeStress yes;
""")
    write(out, "constant/thermalProperties", """
C { type uniform; value 434; }
k { type uniform; value 60.5; }
alpha { type uniform; value 1.1e-05; }
thermalStress no;
""")
    n = o.max_iterations
    write(out, "system/controlDict", f"""
application solidDisplacementFoam;
startFrom startTime; startTime 0; stopAt endTime; endTime {n}; deltaT 1;
writeControl timeStep; writeInterval {n}; purgeWrite 0;
writeFormat ascii; writePrecision 10; writeCompression off;
timeFormat general; timePrecision 8; runTimeModifiable false;
functions
{{
    tip
    {{
        type surfaceFieldValue; libs (fieldFunctionObjects);
        writeControl timeStep; writeInterval 500; log false; writeFields false;
        regionType patch; name tractionEnd; operation areaAverage; fields (D);
    }}
    converged
    {{
        type runTimeControl; libs (utilityFunctionObjects); timeStart 2000;
        conditions {{ residual {{ type equationInitialResidual; fields (D); value {o.residual:g}; mode minimum; }} }}
    }}
}}
""")
    write(out, "system/fvSchemes", """
d2dt2Schemes { default steadyState; }
ddtSchemes { default Euler; }
gradSchemes { default leastSquares; }
divSchemes { default none; div(sigmaD) Gauss linear; }
laplacianSchemes { default none; laplacian(DD,D) Gauss linear corrected; laplacian(DT,T) Gauss linear corrected; }
interpolationSchemes { default linear; }
snGradSchemes { default none; }
""")
    write(out, "system/fvSolution", """
solvers { "(D|T)" { solver GAMG; tolerance 1e-10; relTol 0.9; smoother GaussSeidel; nCellsInCoarsestLevel 20; } }
stressAnalysis { compactNormalStress yes; nCorrectors 1; D 1e-10; }
""")
    write(out, "system/decomposeParDict", "numberOfSubdomains 1;\nmethod simple;\ncoeffs { n (1 1 1); }\n")
    allrun(out, f"""
runApplication blockMesh
# tens of thousands of tiny iterations: MPI latency dominates when ranks share cores, so the dev
# containers (SIMKIVO_MPIRUN_FLAGS unset) stay serial
[ -n "${{SIMKIVO_MPIRUN_FLAGS+set}}" ] || NP=1
max_ranks={max(1, nx * ny // CELLS_PER_RANK)}
[ "${{NP:-1}}" -le "$max_ranks" ] || NP=$max_ranks
foamDictionary -entry coeffs/n -set "(${{NP:-1}} 1 1)" system/decomposeParDict >/dev/null 2>&1
""" + solve("solidDisplacementFoam") + """
# stopped by the residual (converged) or by the iteration limit
if grep -q "condition satisfied" log.solidDisplacementFoam; then echo yes > CONVERGED; else echo no > CONVERGED; fi
""")
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "openfoam", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_case.sh",
            "cells": nx * ny, "estimates": estimates(p)}


RESULT = "postProcessing/tip/0/surfaceFieldValue.dat"


def _rows(text: str) -> list[list[float]]:
    rows = []
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            rows.append([float(x) for x in line.replace("(", " ").replace(")", " ").split()])
    return rows


def kpis(tip_text: str, p: BeamParams, converged: str | None = None) -> dict:
    """KPIs from the tip history; reactions from equilibrium (see the module docstring)."""
    rows = _rows(tip_text)
    if not rows:
        return {}
    t, dx, dy = rows[-1][:3]
    axial = p.load_direction == LoadDirection.axial
    out = {"tip_deflection_m": abs(dx if axial else dy), "iterations": int(t),
           "reaction_force_n": abs(p.tip_load_n),
           "root_moment_nm": 0.0 if axial else abs(p.tip_load_n) * p.length_m}
    if converged:  # "yes" / "no" (a string: booleans are hidden from the chat tools)
        out["converged"] = converged.strip()
    return out


def series(tip_text: str, p: BeamParams) -> dict:
    rows = _rows(tip_text)
    i = 1 if p.load_direction == LoadDirection.axial else 2
    return {"iteration": [r[0] for r in rows], "tip_deflection_m": [abs(r[i]) for r in rows]}
