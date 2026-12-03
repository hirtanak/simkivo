"""Crash box: thin-walled rectangular tube with optional crush-initiator beads.

The CAD model is the shell *mid-surface* (what the explicit solver meshes); thickness is a
property, not geometry. Units: mm. The tube axis is +Z, base at z=0.
"""

from __future__ import annotations

import itertools

import cadquery as cq
from pydantic import BaseModel, Field, model_validator


class Bead(BaseModel):
    z: float = Field(description="axial position of the bead centre [mm]")
    depth: float = Field(4.0, gt=0, description="inward indent of the side walls [mm]")
    width: float = Field(12.0, gt=0, description="axial length of the bead [mm]")
    faces: str = Field("x", pattern="^(x|y|xy)$", description="which wall pairs are indented")


class CrashBoxParams(BaseModel):
    width: float = Field(60.0, gt=0, description="section size along X [mm]")
    depth: float = Field(60.0, gt=0, description="section size along Y [mm]")
    length: float = Field(200.0, gt=0, description="tube length along Z [mm]")
    thickness: float = Field(1.6, gt=0, description="wall thickness [mm] (shell property)")
    beads: list[Bead] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_beads(self) -> CrashBoxParams:
        for b in self.beads:
            if not (b.width / 2 < b.z < self.length - b.width / 2):
                raise ValueError(f"bead at z={b.z} does not fit inside the tube")
            if b.depth >= min(self.width, self.depth) / 4:
                raise ValueError(f"bead depth {b.depth} is too deep for the section")
        zs = sorted(b.z for b in self.beads)
        widths = {b.z: b.width for b in self.beads}
        for a, c in itertools.pairwise(zs):
            if c - a < (widths[a] + widths[c]) / 2:
                raise ValueError(f"beads at z={a} and z={c} overlap")
        return self


def _section(p: CrashBoxParams, z: float, bead: Bead | None) -> cq.Wire:
    w, d = p.width / 2, p.depth / 2
    if bead is not None:
        if "x" in bead.faces:
            w -= bead.depth
        if "y" in bead.faces:
            d -= bead.depth
    pts = [cq.Vector(-w, -d, z), cq.Vector(w, -d, z), cq.Vector(w, d, z), cq.Vector(-w, d, z)]
    return cq.Wire.makePolygon(pts, close=True)


def stations(p: CrashBoxParams) -> list[tuple[float, Bead | None]]:
    """Axial sections: plain section at the ends and around each bead, indented at its centre."""
    st: list[tuple[float, Bead | None]] = [(0.0, None)]
    for b in sorted(p.beads, key=lambda b: b.z):
        st += [(b.z - b.width / 2, None), (b.z, b), (b.z + b.width / 2, None)]
    st.append((p.length, None))
    return st


def midsurface(p: CrashBoxParams) -> cq.Shell:
    """Open tube mid-surface as one shell (faces share edges -> conformal mesh)."""
    wires = [_section(p, z, b) for z, b in stations(p)]
    solid = cq.Solid.makeLoft(wires, ruled=True)
    eps = 1e-6
    side_faces = [
        f for f in solid.Faces()
        if not (abs(f.Center().z) < eps or abs(f.Center().z - p.length) < eps)
    ]
    return cq.Shell.makeShell(side_faces)


def export(p: CrashBoxParams, step_path: str) -> cq.Shell:
    shell = midsurface(p)
    cq.exporters.export(cq.Workplane().add(shell), step_path)
    return shell
