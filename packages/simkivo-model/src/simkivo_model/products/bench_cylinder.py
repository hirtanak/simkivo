"""Bench product: 2D laminar flow past a cylinder in a channel (OpenFOAM simpleFoam, Gmsh mesh).

Origin at the lower corner of the inlet, flow along +x, channel walls at y=0 and y=height. The
2D mesh (triangles, quad boundary layer on the cylinder) is extruded one cell along z and
converted with gmshToFoam on the cluster.
"""

from __future__ import annotations

import math
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from ..foam_dict import allrun, decompose, solve, write

DEPTH = 0.01  # extrusion depth [m]; forces are reported per metre of depth


class Profile(str, Enum):
    uniform = "uniform"
    parabolic = "parabolic"


class CylinderParams(BaseModel):
    channel_length_m: float = Field(1.0, gt=0, le=100, description="channel length [m]")
    channel_height_m: float = Field(0.2, gt=0, le=100, description="channel height (wall to wall) [m]")
    diameter_m: float = Field(0.05, gt=0, description="cylinder diameter [m]")
    center_x_m: float = Field(0.15, gt=0, description="cylinder centre, distance from the inlet [m]")
    center_y_m: float = Field(0.1, gt=0, description="cylinder centre, distance from the bottom wall [m]")
    inlet_profile: Profile = Field(Profile.uniform, description="inlet velocity profile")
    inlet_velocity_ms: float = Field(0.1, gt=0, description="inlet velocity: the uniform value, or the "
                                     "maximum (centre-line) value of a parabolic profile [m/s]")
    kinematic_viscosity_m2s: float = Field(2e-4, gt=0, description="kinematic viscosity [m^2/s]")
    density_kgm3: float = Field(1000.0, gt=0, description="density [kg/m^3]")
    ref_velocity_ms: float | None = Field(None, gt=0, description="reference velocity of the force "
                                          "coefficients Cd, Cl [m/s]; default: inlet_velocity_ms")
    ref_length_m: float | None = Field(None, gt=0, description="reference length of the force "
                                       "coefficients [m]; default: the diameter")

    @model_validator(mode="after")
    def _inside(self):
        r = self.diameter_m / 2
        if not (r < self.center_y_m < self.channel_height_m - r and r < self.center_x_m < self.channel_length_m - r):
            raise ValueError("the cylinder must lie inside the channel")
        return self

    @property
    def u_ref(self) -> float:
        return self.ref_velocity_ms or self.inlet_velocity_ms

    @property
    def l_ref(self) -> float:
        return self.ref_length_m or self.diameter_m


class CylinderOptions(BaseModel):
    cells_around_cylinder: int = Field(160, ge=32, le=800, title="Cells around the cylinder")
    max_iterations: int = Field(4000, ge=100, le=100000, title="Iteration limit")


def estimates(p: CylinderParams) -> dict:
    mean = p.inlet_velocity_ms * (2 / 3 if p.inlet_profile == Profile.parabolic else 1)
    return {"mean_inlet_velocity_ms": mean, "reynolds_mean_diameter": mean * p.diameter_m / p.kinematic_viscosity_m2s}


def mesh(p: CylinderParams, o: CylinderOptions, path: Path) -> int:
    import gmsh

    r = p.diameter_m / 2
    hc = math.pi * p.diameter_m / o.cells_around_cylinder
    hfar = min(16 * hc, p.channel_height_m / 8)
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("cylinder")
        occ = gmsh.model.occ
        rect = occ.addRectangle(0, 0, 0, p.channel_length_m, p.channel_height_m)
        disk = occ.addDisk(p.center_x_m, p.center_y_m, 0, r, r)
        surf = occ.cut([(2, rect)], [(2, disk)])[0][0][1]
        # extrude one cell along z before meshing: the 2D mesh of the base is copied layer-wise
        ext = occ.extrude([(2, surf)], 0, 0, DEPTH, numElements=[1], recombine=True)
        occ.synchronize()
        circle = [c for _, c in gmsh.model.getBoundary([(2, surf)], oriented=False)
                  if gmsh.model.getBoundingBox(1, c)[3] - gmsh.model.getBoundingBox(1, c)[0] < 1.01 * p.diameter_m]
        f = gmsh.model.mesh.field
        dist = f.add("Distance")
        f.setNumbers(dist, "CurvesList", circle)
        f.setNumber(dist, "Sampling", 400)
        thr = f.add("Threshold")
        f.setNumber(thr, "InField", dist)
        f.setNumber(thr, "SizeMin", hc)
        f.setNumber(thr, "SizeMax", hfar)
        f.setNumber(thr, "DistMin", 0.2 * r)
        f.setNumber(thr, "DistMax", 0.2 * r + 2 * (hfar - hc) / 0.15 / 1)  # ~15% growth
        f.setAsBackgroundMesh(thr)
        bl = f.add("BoundaryLayer")
        f.setNumbers(bl, "CurvesList", circle)
        f.setNumber(bl, "Size", hc / 4)
        f.setNumber(bl, "Ratio", 1.2)
        f.setNumber(bl, "Thickness", min(0.15 * p.diameter_m, 4 * hc))
        f.setNumber(bl, "Quads", 1)
        f.setAsBoundaryLayer(bl)
        for k, v in (("Mesh.MeshSizeExtendFromBoundary", 0), ("Mesh.MeshSizeFromPoints", 0),
                     ("Mesh.MeshSizeFromCurvature", 0), ("Mesh.Algorithm", 6)):
            gmsh.option.setNumber(k, v)
        gmsh.model.mesh.generate(3)
        vol = [t for d, t in ext if d == 3]
        groups: dict[str, list[int]] = {"inlet": [], "outlet": [], "walls": [], "cylinder": [], "frontAndBack": []}
        eps = 1e-5  # OCC bounding boxes are padded by the geometric tolerance
        for _, s in gmsh.model.getEntities(2):
            x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(2, s)
            if z1 - z0 < eps:
                groups["frontAndBack"].append(s)
            elif x1 - x0 < eps:
                groups["inlet" if x0 < eps else "outlet"].append(s)
            elif y1 - y0 < eps:
                groups["walls"].append(s)
            else:
                groups["cylinder"].append(s)
        for name, tags in groups.items():
            gmsh.model.setPhysicalName(2, gmsh.model.addPhysicalGroup(2, tags), name)
        gmsh.model.setPhysicalName(3, gmsh.model.addPhysicalGroup(3, vol), "fluid")
        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.write(str(path))
        _, elems, _ = gmsh.model.mesh.getElements(3)
        return sum(len(e) for e in elems)
    finally:
        gmsh.finalize()


def _inlet(p: CylinderParams) -> str:
    u, h = p.inlet_velocity_ms, p.channel_height_m
    if p.inlet_profile == Profile.uniform:
        return f"type fixedValue; value uniform ({u:.9g} 0 0);"
    rows = " ".join(f"({y:.9g} ({4 * u * y * (h - y) / h**2:.9g} 0 0))"
                    for y in (h * i / 400 for i in range(401)))
    return f"type fixedProfile; direction (0 1 0); origin 0; profile table ({rows});"


def write_case(out: Path, p: CylinderParams, o: CylinderOptions) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    cells = mesh(p, o, out / "mesh.msh")
    r = p.diameter_m / 2
    cx, cy = p.center_x_m, p.center_y_m
    write(out, "0/U", f"""
dimensions [0 1 -1 0 0 0 0];
internalField uniform (0 0 0);
boundaryField
{{
    inlet {{ {_inlet(p)} }}
    outlet {{ type zeroGradient; }}
    walls {{ type noSlip; }}
    cylinder {{ type noSlip; }}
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
    walls { type zeroGradient; }
    cylinder { type zeroGradient; }
    frontAndBack { type empty; }
}
""", cls="volScalarField")
    write(out, "constant/transportProperties", f"transportModel Newtonian;\nnu {p.kinematic_viscosity_m2s:.9g};\n")
    write(out, "constant/turbulenceProperties", "simulationType laminar;\n")
    write(out, "system/blockMeshDict", "scale 1;\nvertices ();\nblocks ();\nboundary ();\n")  # unused
    write(out, "system/controlDict", f"""
application simpleFoam;
startFrom startTime; startTime 0; stopAt endTime; endTime {o.max_iterations}; deltaT 1;
writeControl timeStep; writeInterval {o.max_iterations}; purgeWrite 0;
writeFormat ascii; writePrecision 10; writeCompression off; timeFormat general; timePrecision 8;
runTimeModifiable false;
functions
{{
    forceCoeffs1
    {{
        type forceCoeffs; libs (forces); writeControl timeStep; writeInterval 1; log false;
        patches (cylinder); rho rhoInf; rhoInf {p.density_kgm3:.9g};
        CofR ({cx:.9g} {cy:.9g} 0); liftDir (0 1 0); dragDir (1 0 0); pitchAxis (0 0 1);
        magUInf {p.u_ref:.9g}; lRef {p.l_ref:.9g}; Aref {p.l_ref * DEPTH:.9g};
    }}
    forces1
    {{
        type forces; libs (forces); writeControl timeStep; writeInterval 1; log false;
        patches (cylinder); rho rhoInf; rhoInf {p.density_kgm3:.9g}; CofR ({cx:.9g} {cy:.9g} 0);
    }}
    surfaceProbes
    {{
        type patchProbes; libs (sampling); writeControl timeStep; writeInterval 1; log false;
        patches (cylinder); fields (p);
        probeLocations (({cx - r:.9g} {cy:.9g} {DEPTH / 2}) ({cx + r:.9g} {cy:.9g} {DEPTH / 2}));
    }}
}}
""")
    write(out, "system/fvSchemes", """
ddtSchemes { default steadyState; }
gradSchemes { default Gauss linear; grad(U) cellLimited Gauss linear 1; }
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
SIMPLE { nNonOrthogonalCorrectors 1; consistent yes; residualControl { p 1e-7; U 1e-8; } }
relaxationFactors { equations { U 0.9; ".*" 0.9; } }
""")
    decompose(out)
    allrun(out, """
runApplication gmshToFoam mesh.msh
b=constant/polyMesh/boundary
foamDictionary -entry entry0/frontAndBack/type -set empty $b >/dev/null
foamDictionary -entry entry0/frontAndBack/inGroups -remove $b >/dev/null 2>&1 || true
for w in walls cylinder; do
  foamDictionary -entry entry0/$w/type -set wall $b >/dev/null
  foamDictionary -entry entry0/$w/inGroups -remove $b >/dev/null 2>&1 || true
done
runApplication checkMesh
""" + solve("simpleFoam"))
    (out / "params.json").write_text(p.model_dump_json(indent=2))
    return {"solver": "openfoam", "command": "${SIMKIVO_SOLVERS:-/opt/solvers}/openfoam/run_case.sh",
            "cells": cells, "estimates": estimates(p)}


def _table(text: str) -> tuple[list[str], list[list[float]]]:
    cols, rows = [], []
    for ln in text.splitlines():
        if ln.startswith("#"):
            parts = ln[1:].split()
            if parts and parts[0] == "Time":
                cols = parts
        elif ln.strip():
            rows.append([float(x) for x in ln.replace("(", " ").replace(")", " ").split()])
    return cols, rows


def kpis(coeff_text: str, force_text: str, probe_text: str, p: CylinderParams) -> dict:
    cols, rows = _table(coeff_text)
    if not rows:
        return {}
    last = dict(zip(cols, rows[-1]))
    out = {"iterations": int(last["Time"]), "Cd": last.get("Cd"), "Cl": last.get("Cl"),
           "coeff_ref_velocity_ms": p.u_ref, "coeff_ref_length_m": p.l_ref}
    _, frows = _table(force_text)
    if frows:  # Time, total (x y z), pressure (x y z), viscous (x y z)
        fx, fy = frows[-1][1], frows[-1][2]
        out |= {"drag_per_depth_n_m": fx / DEPTH, "lift_per_depth_n_m": fy / DEPTH}
    _, prows = _table(probe_text)
    if prows and len(prows[-1]) >= 3:  # front and rear stagnation points (kinematic pressure)
        out |= {"p_front_pa": prows[-1][1] * p.density_kgm3, "p_rear_pa": prows[-1][2] * p.density_kgm3,
                "dp_front_rear_pa": (prows[-1][1] - prows[-1][2]) * p.density_kgm3}
    return out


def series(coeff_text: str) -> dict:
    cols, rows = _table(coeff_text)
    if not rows:
        return {}
    idx = {c: i for i, c in enumerate(cols)}
    return {"iteration": [r[0] for r in rows], "Cd": [r[idx["Cd"]] for r in rows],
            "Cl": [r[idx["Cl"]] for r in rows]}
