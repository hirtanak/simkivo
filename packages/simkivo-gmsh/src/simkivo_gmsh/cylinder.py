# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Hiroshi Tanaka
"""Gmsh mesh of the bench_cylinder product: a channel with a cylinder, one cell deep."""

from __future__ import annotations

import math
from pathlib import Path

import gmsh
from simkivo_model.products.bench_cylinder import DEPTH, CylinderOptions, CylinderParams


def mesh(p: CylinderParams, o: CylinderOptions, path: Path) -> int:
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
