"""Parametric windscreen for the OpenFOAM motorBike tutorial geometry.

The tutorial bike already carries a windshield (OBJ groups `windshield%26` and its `-shadow`
copy). A design replaces it with this plate: a tapered, raked solid built here in metres
in the tutorial's frame (x downstream, z up, ground z=0, bike centre plane y=0). The bike
geometry itself is not redistributed: the cluster merges this OBJ into the tutorial file.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, model_validator

if TYPE_CHECKING:
    import cadquery as cq  # loaded where it is used: after Gmsh, see meshers.py

# Where the stock windshield meets the fairing (from the tutorial OBJ bounds).
BASE_X, BASE_Z = 0.05, 0.955
# Rider helmet bounding box [m] (x0, x1, z0, z1) and the clearance a screen must keep.
HELMET = (0.35, 0.63, 1.00, 1.35)
CLEARANCE = 0.05
REPLACED_GROUPS = ("windshield%26", "windshield-shadow%75")
GROUP = "screen"


class ScreenParams(BaseModel):
    length: float = Field(0.20, ge=0.08, le=0.40, title="Screen length (m)",
                          description="along the plate, from the fairing edge to the top")
    rake_deg: float = Field(40.0, ge=15.0, le=65.0, title="Rake angle (deg)",
                            description="lean back from vertical")
    width: float = Field(0.32, ge=0.20, le=0.50, title="Base width (m)")
    top_ratio: float = Field(0.70, ge=0.4, le=1.0, title="Top width / base width")
    thickness: float = Field(0.012, ge=0.008, le=0.03, title="Plate thickness (m)",
                             description="thicker than the finest mesh cell so it stays watertight")
    stock: bool = Field(False, title="Keep the tutorial's original windshield",
                        description="baseline case: ignores the screen dimensions")

    @model_validator(mode="after")
    def _clear_of_rider(self) -> ScreenParams:
        if self.stock:
            return self
        x_top, z_top = self.top
        x0, _, z0, _z1 = HELMET
        if z_top > z0 - CLEARANCE and x_top > x0 - CLEARANCE:
            raise ValueError(
                f"screen top at x={x_top:.3f} m, z={z_top:.3f} m is within {CLEARANCE} m of the "
                "rider's helmet; shorten it or reduce the rake angle")
        return self

    @property
    def top(self) -> tuple[float, float]:
        a = math.radians(self.rake_deg)
        return BASE_X + self.length * math.sin(a), BASE_Z + self.length * math.cos(a)

    @property
    def frontal_area_m2(self) -> float:
        """Projected area seen by the flow (x direction)."""
        h = self.length * math.cos(math.radians(self.rake_deg))
        return h * self.width * (1 + self.top_ratio) / 2


def solid(p: ScreenParams) -> cq.Workplane:
    import cadquery as cq

    # Trapezoid in the plate's own plane (u across = y, v up the plate), extruded by thickness,
    # then raked about y and moved onto the fairing edge.
    wb, wt = p.width / 2, p.width * p.top_ratio / 2
    plate = (
        cq.Workplane("YZ")
        .polyline([(-wb, 0), (wb, 0), (wt, p.length), (-wt, p.length)]).close()
        .extrude(p.thickness)
        .edges("|X and >Z").fillet(min(0.03, wt * 0.5))
    )
    return (plate.rotate((0, 0, 0), (0, 1, 0), p.rake_deg)
            .translate((BASE_X - p.thickness / 2, 0, BASE_Z)))


def export_obj(p: ScreenParams, path: str | Path) -> dict:
    shape = solid(p).val()
    verts, tris = shape.tessellate(0.0005, 0.1)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        f.write(f"# simkivo windscreen {p.model_dump_json()}\n")
        for v in verts:
            f.write(f"v {v.x:.6f} {v.y:.6f} {v.z:.6f}\n")
        f.write(f"g {GROUP}\n")
        for a, b, c in tris:
            f.write(f"f {a + 1} {b + 1} {c + 1}\n")
    bb = shape.BoundingBox()
    return {"triangles": len(tris), "volume_m3": shape.Volume(),
            "top_xz": [round(c, 4) for c in p.top], "frontal_area_m2": round(p.frontal_area_m2, 5),
            "bbox": [[bb.xmin, bb.ymin, bb.zmin], [bb.xmax, bb.ymax, bb.zmax]]}


def latin_hypercube(n: int, seed: int = 7) -> list[ScreenParams]:
    """n space-filling designs over (length, rake, width), skipping ones that hit the rider."""
    import random

    rng = random.Random(seed)
    ranges = {"length": (0.10, 0.35), "rake_deg": (25.0, 55.0), "width": (0.25, 0.45)}
    out: list[ScreenParams] = []
    attempts = 0
    while len(out) < n and attempts < 200:
        attempts += 1
        strata = {k: rng.sample(range(n), n) for k in ranges}
        out.clear()
        for i in range(n):
            vals = {k: lo + (strata[k][i] + rng.random()) / n * (hi - lo)
                    for k, (lo, hi) in ranges.items()}
            try:
                out.append(ScreenParams(**{k: round(v, 3) for k, v in vals.items()}))
            except ValueError:
                break
    if len(out) < n:
        raise RuntimeError("could not place all designs clear of the rider")
    return out
