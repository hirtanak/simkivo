"""Ahmed body (Ahmed, Ramm & Faltin 1984): the standard bluff-body for automotive aero.

Nose at x=0 pointing upstream (-x), flow along +x, body centred on y=0, ground at z=0.
Built in mm; exported in metres for OpenFOAM. Stilts are omitted (body floats at `clearance`).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    import cadquery as cq  # loaded where it is used: after Gmsh, see meshers.py


class AhmedParams(BaseModel):
    length: float = Field(1044.0, gt=0, description="[mm]")
    width: float = Field(389.0, gt=0, description="[mm]")
    height: float = Field(288.0, gt=0, description="[mm]")
    nose_radius: float = Field(100.0, gt=0, description="front edge radius [mm]")
    slant_angle: float = Field(25.0, ge=0, le=45, description="rear slant angle [deg]")
    slant_length: float = Field(222.0, gt=0, description="length of the slanted surface [mm]")
    clearance: float = Field(50.0, ge=0, description="ground clearance [mm]")

    @property
    def frontal_area_m2(self) -> float:
        return self.width * self.height * 1e-6


def solid(p: AhmedParams) -> cq.Workplane:
    import cadquery as cq

    body = (
        cq.Workplane("XY")
        .box(p.length, p.width, p.height, centered=(False, True, False))
        .translate((0, 0, p.clearance))
        .faces("<X").edges().fillet(p.nose_radius)
    )
    if p.slant_angle > 0:
        a = math.radians(p.slant_angle)
        dx, dz = p.slant_length * math.cos(a), p.slant_length * math.sin(a)
        top = p.clearance + p.height
        wedge = (
            cq.Workplane("XZ")
            .polyline([(p.length - dx, top), (p.length + 1, top), (p.length + 1, top - dz - 1 * math.tan(a))])
            .close()
            .extrude(p.width, both=True)
        )
        body = body.cut(wedge)
    return body


def export_obj(p: AhmedParams, path: str | Path, tolerance_mm: float = 0.2,
               angular_rad: float = 0.05) -> dict:
    """Triangulate and write an OBJ in metres (OpenFOAM triSurface)."""
    shape = solid(p).val()
    verts, tris = shape.tessellate(tolerance_mm, angular_rad)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        f.write(f"# Ahmed body {p.model_dump_json()}\n")
        for v in verts:
            f.write(f"v {v.x / 1000:.6f} {v.y / 1000:.6f} {v.z / 1000:.6f}\n")
        f.write("g motorBike\n")
        for a, b, c in tris:
            f.write(f"f {a + 1} {b + 1} {c + 1}\n")
    bb = shape.BoundingBox()
    return {"triangles": len(tris), "volume_m3": shape.Volume() * 1e-9,
            "bbox_m": [[bb.xmin / 1000, bb.ymin / 1000, bb.zmin / 1000],
                       [bb.xmax / 1000, bb.ymax / 1000, bb.zmax / 1000]]}


def export_step(p: AhmedParams, path: str | Path) -> None:
    import cadquery as cq

    cq.exporters.export(solid(p), str(path))
