"""Crash box: thin-walled rectangular tube with optional crush-initiator beads.

The CAD model is the shell *mid-surface* (what the explicit solver meshes); thickness is a
property, not geometry. Units: mm. The tube axis is +Z, base at z=0.
"""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, model_validator

if TYPE_CHECKING:
    import cadquery as cq  # loaded where it is used: after Gmsh, see meshers.py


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
    import cadquery as cq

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
    import cadquery as cq

    wires = [_section(p, z, b) for z, b in stations(p)]
    solid = cq.Solid.makeLoft(wires, ruled=True)
    eps = 1e-6
    side_faces = [
        f for f in solid.Faces()
        if not (abs(f.Center().z) < eps or abs(f.Center().z - p.length) < eps)
    ]
    return cq.Shell.makeShell(side_faces)


def export(p: CrashBoxParams, step_path: str) -> cq.Shell:
    import cadquery as cq

    shell = midsurface(p)
    cq.exporters.export(cq.Workplane().add(shell), step_path)
    return shell


# --- numbers for trajectory models (e.g. AutoSim) ------------------------------------------

BEADS_PER_FACE = 2  # bead columns per face; designs with more are left out of a fixed-width table


def trajectory_scalars(p: CrashBoxParams, per_face: int = BEADS_PER_FACE) -> dict[str, float]:
    """The design as fixed numbers: the section, then per face (x, y) the bead count and, from the
    struck end (highest z) down, each bead's height, depth and width (0 where there is none).
    A bead on both faces ("xy") counts on each. Raises ValueError when a face has more beads."""
    out = {"width_mm": p.width, "depth_mm": p.depth, "length_mm": p.length,
           "thickness_mm": p.thickness, "n_beads": float(len(p.beads))}
    for face in ("x", "y"):
        beads = sorted((b for b in p.beads if face in b.faces), key=lambda b: -b.z)
        if len(beads) > per_face:
            raise ValueError(f"{len(beads)} beads on the {face} faces (at most {per_face})")
        out[f"bead_{face}_n"] = float(len(beads))
        for k in range(per_face):
            b = beads[k] if k < len(beads) else None
            out[f"bead_{face}{k + 1}_z_mm"] = b.z if b else 0.0
            out[f"bead_{face}{k + 1}_depth_mm"] = b.depth if b else 0.0
            out[f"bead_{face}{k + 1}_width_mm"] = b.width if b else 0.0
    return out


def design_group(p: CrashBoxParams) -> tuple[str, str]:
    """(group, subgroup): the bead count decides the group models are judged by; the faces holding
    the beads, from the struck end down, only break it down for display."""
    n = len(p.beads)
    group = "plain" if n == 0 else "1 bead" if n == 1 else f"{n} beads" if n == 2 else "3+ beads"
    faces = "+".join(b.faces for b in sorted(p.beads, key=lambda b: -b.z))
    return group, f"{group} {faces}" if faces else group
