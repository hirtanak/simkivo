# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Hiroshi Tanaka
"""Gmsh meshing of shell mid-surfaces (STEP) into quad-dominant shell meshes."""

from __future__ import annotations

from pathlib import Path

import gmsh  # loaded before CadQuery: the other way round Gmsh 5.0.0 crashed on macOS when it read a STEP file
import numpy as np
from simkivo_model.shell_mesh import ShellMesh


def mesh_shell(step_path: str | Path, size: float, recombine: bool = True) -> ShellMesh:
    """Mesh all faces of a STEP shell with target element size `size` (model units)."""
    gmsh.initialize(["-noenv"], interruptible=False)  # callable off the main thread
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("shell")
        gmsh.model.occ.importShapes(str(step_path))
        gmsh.model.occ.removeAllDuplicates()  # fuse coincident edges -> conformal mesh
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMin", size * 0.5)
        gmsh.option.setNumber("Mesh.MeshSizeMax", size)
        if recombine:
            gmsh.option.setNumber("Mesh.RecombineAll", 1)
            gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 1)  # blossom
            gmsh.option.setNumber("Mesh.Algorithm", 8)  # frontal-Delaunay for quads
        gmsh.model.mesh.generate(2)

        tags, coords, _ = gmsh.model.mesh.getNodes()
        index = {int(t): i for i, t in enumerate(tags)}
        nodes = coords.reshape(-1, 3)
        quads, trias = [], []
        etypes, _, enodes = gmsh.model.mesh.getElements(dim=2)
        for et, conn in zip(etypes, enodes):
            ids = np.array([index[int(t)] + 1 for t in conn])
            if et == 3:
                quads.append(ids.reshape(-1, 4))
            elif et == 2:
                trias.append(ids.reshape(-1, 3))
        q = np.vstack(quads) if quads else np.zeros((0, 4), int)
        t = np.vstack(trias) if trias else np.zeros((0, 3), int)
    finally:
        gmsh.finalize()
    return _compact(nodes, q, t)


def _compact(nodes: np.ndarray, quads: np.ndarray, trias: np.ndarray) -> ShellMesh:
    """Drop nodes not used by any element and renumber 1..N."""
    used = np.unique(np.concatenate([quads.ravel(), trias.ravel()]))
    remap = np.zeros(len(nodes) + 1, int)
    remap[used] = np.arange(1, len(used) + 1)
    return ShellMesh(nodes[used - 1], remap[quads], remap[trias])
