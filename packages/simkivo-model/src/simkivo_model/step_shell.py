# SPDX-License-Identifier: MIT
# Copyright (c) 2026 hirtanak
# Derived from MeshNavo's SimKivo integration code (originally MIT OR Apache-2.0).
# MIT is selected for this file; see packages/simkivo-model/LICENSES/MeshNavo-MIT.txt
# and docs/compliance/meshnavo-integration.md (source identity and owner confirmation).
# Changed for Simkivo: target mean element edge length instead of a longest-edge upper bound;
# shells of four-sided faces are divided edge by edge.
"""Read planar, straight-edged STEP shells with CadQuery and mesh them with MeshNavo.

CAD topology supplies vertex and edge identity, so both uses of a shared edge
have identical node IDs in the assembled mesh. There are two ways to divide it:

- "edges", when every face is a convex quadrilateral: each edge gets the number
  of elements that fits its length. Opposite edges of a face get the same
  number, and so do all edges linked that way through the shell. Each face is
  a grid of equal blocks; MeshNavo meshes one square block, which is mapped
  onto them.
- "halving", for all other shells: MeshNavo meshes each face with the same
  dyadic subdivision depth, the one whose mean element edge is closest to the
  element size. Each step halves every edge, so the mean can be off by a
  third, and elements keep the proportions of their CAD face.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import gcd
from pathlib import Path

import meshnavo
import numpy as np

_GEOMETRY_TOL_MM = 1e-7
_MAX_TRIANGLES = 500_000  # before recombination: about 250,000 quads


@dataclass(frozen=True)
class StepShell:
    nodes: np.ndarray
    quads: np.ndarray
    triangles: np.ndarray
    faces: int
    shared_edges: int
    boundary_segments: int
    area_mm2: float
    max_edge_mm: float
    method: str  # "edges" or "halving"
    levels: int | None  # subdivision depth of "halving"


@dataclass(frozen=True)
class _Face:
    vertices: tuple
    edges: tuple
    xyz: np.ndarray
    xy: np.ndarray
    normal: np.ndarray
    area: float


def _straight_edge(edge, a, b):
    kind = edge.geomType()
    if kind == "LINE":
        return True
    if kind != "BSPLINE":
        return False
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    curve = BRepAdaptor_Curve(edge.wrapped).BSpline()
    poles = np.array([curve.Pole(i).Coord() for i in range(1, curve.NbPoles() + 1)])
    axis = (b - a) / np.linalg.norm(b - a)
    distances = (poles - a) @ axis
    deltas = np.diff(distances)
    return (np.max(np.linalg.norm(np.cross(poles - a, axis), axis=1)) <= _GEOMETRY_TOL_MM
            and (np.all(deltas >= 0) or np.all(deltas <= 0)))


def _planar_face(face, origin, normal):
    kind = face.geomType()
    if kind == "PLANE":
        return True
    if kind != "BSPLINE":
        return False
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    surface = BRepAdaptor_Surface(face.wrapped).BSpline()
    poles = np.array([surface.Pole(i, j).Coord()
                      for i in range(1, surface.NbUPoles() + 1)
                      for j in range(1, surface.NbVPoles() + 1)])
    return np.max(np.abs((poles - origin) @ normal)) <= _GEOMETRY_TOL_MM


def _children(shape):
    from OCP.TopoDS import TopoDS_Iterator

    children = TopoDS_Iterator(shape)
    while children.More():
        yield children.Value()
        children.Next()


def _ordered_wire(face, index):
    import cadquery as cq
    from OCP.BRep import BRep_Tool
    from OCP.BRepTools import BRepTools_WireExplorer
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopoDS import TopoDS

    outer = face.outerWire().wrapped
    # A face owns wires directly, and each wire owns its edge occurrences.
    # Avoid rebuilding recursive maps for the face and its outer wire.
    if any(not child.IsSame(outer) for child in _children(face.wrapped)
           if child.ShapeType() == TopAbs_WIRE):
        raise ValueError(f"STEP face {index}: holes are unsupported")
    expected_edges = {
        cq.Edge(edge) for edge in _children(outer)
        if not BRep_Tool.Degenerated_s(TopoDS.Edge_s(edge))
    }
    vertices, edges = [], []
    explorer = BRepTools_WireExplorer(outer, face.wrapped)
    while explorer.More():
        edges.append(cq.Edge(explorer.Current()))
        vertices.append(cq.Vertex(explorer.CurrentVertex()))
        explorer.Next()
    if (len(edges) < 3 or len(edges) != len(expected_edges)
            or set(edges) != expected_edges or len(set(vertices)) != len(vertices)):
        raise ValueError(f"STEP face {index}: incomplete or repeated wire")
    return vertices, edges


def _read_shell(path):
    import cadquery as cq

    try:
        imported = cq.importers.importStep(str(path), unit="MM")
    except ValueError as error:
        raise ValueError(f"Unable to import STEP geometry from {Path(path).name}") from error

    shapes = imported.vals()
    if len(shapes) != 1 or not isinstance(shapes[0], cq.Shell):
        raise ValueError("STEP must contain one topological shell")
    return shapes[0].wrapped


def _read_faces(path):
    import cadquery as cq

    shell = _read_shell(path)
    faces = []
    for index, shape in enumerate(_children(shell), 1):
        face = cq.Face(shape)
        vertices, edges = _ordered_wire(face, index)
        xyz = np.array([vertex.toTuple() for vertex in vertices])
        following = np.roll(xyz, -1, axis=0)
        border = following - xyz
        if not np.isfinite(xyz).all() or np.any(np.linalg.norm(border, axis=1) <= _GEOMETRY_TOL_MM):
            raise ValueError(f"STEP face {index}: invalid vertex or short edge")
        normal = np.array(face.normalAt().toTuple())
        if not _planar_face(face, xyz[0], normal) or np.max(
                np.abs((xyz - xyz[0]) @ normal)) > _GEOMETRY_TOL_MM:
            raise ValueError(f"STEP face {index}: curved surfaces are unsupported")
        if any(not _straight_edge(edge, a, b)
               for edge, a, b in zip(edges, xyz, following, strict=True)):
            raise ValueError(f"STEP face {index}: curved edges are unsupported")

        u = border[0] / np.linalg.norm(border[0])
        v = np.cross(normal, u)
        xy = (xyz - xyz[0]) @ np.stack((u, v)).T
        x, y = xy.T
        area2 = np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))
        if area2 < 0:
            order = [0, *range(len(vertices) - 1, 0, -1)]
            vertices = [vertices[i] for i in order]
            edges.reverse()
            xyz, xy = xyz[order], xy[order]
        area = face.Area()
        if not np.isclose(abs(area2) / 2, area, rtol=1e-8, atol=0.):
            raise ValueError(f"STEP face {index}: polygon area differs from CAD")
        faces.append((_Face(tuple(vertices), tuple(edges), xyz, xy, normal, area), u, v))
    if not faces:
        raise ValueError("STEP shell has no faces")
    return faces


@dataclass(frozen=True)
class _PlanarMesh:
    points: np.ndarray
    edge_rows: tuple[np.ndarray, ...]
    cell_rows: tuple[np.ndarray, np.ndarray]


def _face_mesh(face, levels, recombine):
    mesh = meshnavo.polygon(face.xy, list(range(1, len(face.edges) + 1)),
                            levels=levels, recombine=recombine)
    order = np.argsort(mesh.node_ids)
    sorted_ids = mesh.node_ids[order]

    def rows(ids):
        return order[np.searchsorted(sorted_ids, ids)]

    return _PlanarMesh(
        mesh.nodes,
        tuple(rows(np.unique(mesh.lines[mesh.edge_ids == i]))
              for i in range(1, len(face.edges) + 1)),
        (rows(mesh.triangles), rows(mesh.quads)),
    )


def _mean_edge(meshes, uses):
    """Mean edge length over the elements of all faces (an edge counts once per element)."""
    total, count = 0., 0
    for outline, mesh in meshes.items():
        for rows in mesh.cell_rows:
            if len(rows):
                xyz = mesh.points[rows]
                lengths = np.linalg.norm(np.roll(xyz, -1, axis=1) - xyz, axis=2)
                total += uses[outline] * float(lengths.sum())
                count += uses[outline] * lengths.size
    return total / count


def _too_many(size):
    return ValueError(f"element size {size:g} mm exceeds the element limit of the MeshNavo mesher "
                      f"({_MAX_TRIANGLES:,} triangles before recombination): use larger elements")


def _mesh_outlines(faces, outlines, size, recombine):
    """Mesh each distinct outline at the depth whose mean edge is closest to `size`."""
    uses = Counter(outlines)
    distinct = {outline: face for outline, (face, _, _) in zip(outlines, faces, strict=True)}
    triangles = sum(len(face.edges) - 2 for face, _, _ in faces)
    levels, coarser = 0, None
    while True:
        if triangles > _MAX_TRIANGLES:
            # The refused depth would halve every edge (recombination shifts the mean a little):
            # without meshing it, keep the depth before when that is at least as close.
            if coarser is not None and coarser[0] <= size - (coarser[0] + size) / 2:
                return levels - 1, coarser[1]
            raise _too_many(size)
        meshes = {outline: _face_mesh(face, levels, recombine) for outline, face in distinct.items()}
        off = _mean_edge(meshes, uses) - size
        if off <= 0:
            if coarser is not None and coarser[0] <= -off:
                return levels - 1, coarser[1]
            return levels, meshes
        coarser = off, meshes
        levels += 1
        triangles *= 4


def _edge_divisions(faces, size):
    """Elements along each CAD edge when every face is a convex quadrilateral, else None."""
    parent = {}

    def root(edge):
        parent.setdefault(edge, edge)
        while parent[edge] != edge:
            edge = parent[edge]
        return edge

    lengths = {}
    for face, _, _ in faces:
        sides = np.roll(face.xy, -1, axis=0) - face.xy
        after = np.roll(sides, -1, axis=0)
        if len(face.edges) != 4 or np.any(sides[:, 0] * after[:, 1] - sides[:, 1] * after[:, 0] <= 0):
            return None
        lengths.update(zip(face.edges, np.linalg.norm(sides, axis=1), strict=True))
        for a, b in (face.edges[0::2], face.edges[1::2]):
            parent[root(a)] = root(b)
    linked = defaultdict(list)
    for edge, length in lengths.items():
        linked[root(edge)].append(length)
    # halves go up, also when rounding errors (e.g. of a turned shell) leave them just below
    return {edge: max(1, int(np.mean(linked[root(edge)]) / size + 0.5 + 1e-6)) for edge in lengths}


def _grid_mesh(face, nu, nv, recombine):
    """A four-sided face as a grid of nu x nv elements, the same number on opposite edges."""
    n = gcd(nu, nv)
    n &= -n  # the largest block MeshNavo can halve down to single elements
    block = meshnavo.polygon([(0., 0.), (1., 0.), (1., 1.), (0., 1.)], [1, 2, 3, 4],
                             levels=n.bit_length() - 1, recombine=recombine)
    order = np.argsort(block.node_ids)
    ij = np.rint(block.nodes[:, :2] * n).astype(np.int64)
    corners = np.stack(np.meshgrid(np.arange(0, nu, n), np.arange(0, nv, n), indexing="ij"), axis=-1).reshape(-1, 1, 2)

    def cells(ids):
        at = ij[order[np.searchsorted(block.node_ids, ids, sorter=order)]]  # (cells, corners, 2)
        at = corners[:, None] + at[None]
        return (at[..., 0] * (nv + 1) + at[..., 1]).reshape(-1, ids.shape[1])

    u = np.arange(nu + 1)[:, None, None] / nu
    v = np.arange(nv + 1)[None, :, None] / nv
    a, b, c, d = face.xy
    xy = (1 - u) * (1 - v) * a + u * (1 - v) * b + u * v * c + (1 - u) * v * d
    points = np.concatenate([xy.reshape(-1, 2), np.zeros(((nu + 1) * (nv + 1), 1))], axis=1)
    node = np.arange(len(points)).reshape(nu + 1, nv + 1)
    return _PlanarMesh(points, (node[:, 0], node[-1], node[:, -1], node[0]),
                       (cells(block.triangles), cells(block.quads)))


def _mesh_faces(faces, size, recombine):
    """-> (method, levels, mesh of each face, elements along each edge)"""
    divisions = _edge_divisions(faces, size)
    if divisions is None:
        # Levels, recombination and edge tags are determined by this call and
        # the ordered outline. Reuse exact local inputs only, within this shell.
        outlines = [face.xy.tobytes() for face, _, _ in faces]
        levels, meshes = _mesh_outlines(faces, outlines, size, recombine)
        return ("halving", levels, [meshes[outline] for outline in outlines],
                {edge: 1 << levels for face, _, _ in faces for edge in face.edges})
    counts = [(divisions[face.edges[0]], divisions[face.edges[1]]) for face, _, _ in faces]
    if sum(2 * nu * nv for nu, nv in counts) > _MAX_TRIANGLES:
        raise _too_many(size)
    return ("edges", None, [_grid_mesh(face, *n, recombine) for (face, _, _), n in zip(faces, counts, strict=True)],
            divisions)


def _check_edge_incidence(triangles, quads, boundary_chains, node_count):
    # Order each pair as low <= high. The triangular offset reserves high
    # consecutive keys for that endpoint, including the pair (high, high).
    # This fits in 32 bits for more nodes than a square stride encoding.
    limit = node_count * (node_count + 1) // 2
    dtype = np.uint32 if limit <= np.iinfo(np.uint32).max else np.int64
    endpoints = np.arange(node_count + 1, dtype=np.int64)
    offsets = (endpoints * (endpoints - 1) // 2).astype(dtype)
    stride = node_count + 1

    def edge_keys(a, b):
        keys = offsets[np.maximum(a, b)]
        keys += np.minimum(a, b).astype(dtype, copy=False)
        return keys

    groups = [edge_keys(cells, np.roll(cells, -1, axis=1)).ravel()
              for cells in (triangles, quads) if len(cells)]
    if not groups:
        groups.append(np.empty(0, dtype=dtype))
    keys = groups[0] if len(groups) == 1 else np.concatenate(groups)
    keys.sort()
    repeated = keys[:-1] == keys[1:]
    single = np.ones(len(keys), dtype=bool)
    single[:-1] &= ~repeated
    single[1:] &= ~repeated

    # Deduplicate oriented boundary segments before comparing unordered
    # edges, just as for a set of boundary (start, end) pairs.
    boundary = (
        np.unique(np.concatenate([chain[:-1] * stride + chain[1:] for chain in boundary_chains]))
        if boundary_chains else np.empty(0, dtype=np.int64)
    )
    starts, ends = np.divmod(boundary, stride)
    expected = np.sort(edge_keys(starts, ends))
    if not np.array_equal(keys[single], expected) or np.any(repeated[:-1] & repeated[1:]):
        raise ValueError("STEP mesh has a crack or an over-connected edge")
    return len(boundary)


def read_step_shell(path: str | Path, size: float, *, recombine: bool = True) -> StepShell:
    """Mesh one connected STEP shell with elements of about `size` mm (mean edge length).

    Rejects gaps, nonmanifold seams, holes and curved faces or edges.
    """
    if not np.isfinite(size) or size <= 0:
        raise ValueError("element size must be finite and positive")
    faces = _read_faces(path)
    node_blocks, quads, triangles = [], [], []
    node_count = 0
    vertices, edge_chains = {}, {}
    edge_uses = defaultdict(list)
    area = max_edge = 0.
    method, levels, planar_meshes, divisions = _mesh_faces(faces, size, recombine)

    for face_index, (face, u, v) in enumerate(faces):
        mesh = planar_meshes[face_index]
        points = face.xyz[0] + mesh.points[:, :1] * u + mesh.points[:, 1:2] * v
        local_to_global = np.zeros(len(points), dtype=np.int64)
        welded = points.copy()
        # Number nodes in CAD corner, seam, then interior order. Each face
        # contributes at most one new node for each of its local rows.
        block = np.empty_like(points)
        first_node = node_count

        for vertex, point in zip(face.vertices, face.xyz, strict=True):
            if vertex not in vertices:
                block[node_count - first_node] = point
                node_count += 1
                vertices[vertex] = node_count, point
        for i, edge in enumerate(face.edges):
            j = (i + 1) % len(face.edges)
            start, start_point = vertices[face.vertices[i]]
            end, end_point = vertices[face.vertices[j]]
            direction = face.xyz[j] - face.xyz[i]
            rows = mesh.edge_rows[i]
            projection = (points[rows] - face.xyz[i]) @ direction
            rows = rows[np.argsort(projection, kind="stable")]
            if len(rows) != divisions[edge] + 1:
                raise ValueError(f"STEP face {face_index + 1}: unexpected edge subdivision")
            if start > end:
                rows = rows[::-1]
                start_point, end_point = end_point, start_point
            edge_points = points[rows]
            if edge not in edge_chains:
                interior = edge_points[1:-1]
                chain = np.empty(len(rows), dtype=np.int64)
                chain[0], chain[-1] = min(start, end), max(start, end)
                chain[1:-1] = np.arange(node_count + 1, node_count + len(interior) + 1)
                offset = node_count - first_node
                block[offset:offset + len(interior)] = interior
                node_count += len(interior)
                shared_points = edge_points.copy()
                # Corner coordinates come from the first CAD face that uses the vertex.
                shared_points[0], shared_points[-1] = start_point, end_point
                edge_chains[edge] = chain, shared_points
            chain, shared_points = edge_chains[edge]
            previous = local_to_global[rows]
            if np.any((previous != 0) & (previous != chain)):
                raise ValueError(f"STEP face {face_index + 1}: inconsistent corner ID")
            if np.any(np.linalg.norm(edge_points - shared_points, axis=1) > _GEOMETRY_TOL_MM):
                raise ValueError(f"STEP face {face_index + 1}: shared node coordinates differ")
            local_to_global[rows] = chain
            welded[rows] = shared_points
            edge_uses[edge].append((face_index, start, end))

        unmapped = np.flatnonzero(local_to_global == 0)
        local_to_global[unmapped] = np.arange(node_count + 1, node_count + len(unmapped) + 1)
        offset = node_count - first_node
        block[offset:offset + len(unmapped)] = points[unmapped]
        node_count += len(unmapped)
        node_blocks.append(block[:node_count - first_node])

        for indices, output in zip(mesh.cell_rows, (triangles, quads), strict=True):
            if not len(indices):
                continue
            output.append(local_to_global[indices])
            xyz = np.take(welded, indices, axis=0)
            rays = xyz[:, 1:] - xyz[:, :1]
            cross = np.cross(rays[:, :-1], rays[:, 1:])
            # Project the entire triangle fan array in one matrix-vector operation.
            projections = cross.reshape(-1, 3) @ face.normal
            signed = projections.reshape(cross.shape[:2]).sum(axis=1)
            if not np.isfinite(signed).all() or np.any(signed <= 0.):
                raise ValueError(f"STEP face {face_index + 1}: invalid element orientation")
            area += float(signed.sum()) / 2
            edges = np.roll(xyz, -1, axis=1) - xyz
            dx, dy, dz = edges.transpose(2, 0, 1)
            squared = dx * dx + dy * dy + dz * dz
            max_edge = max(max_edge, float(np.sqrt(squared.max())))

    boundary_chains = []
    adjacent = defaultdict(set)
    shared = 0
    for edge, uses in edge_uses.items():
        if len(uses) == 1:
            boundary_chains.append(edge_chains[edge][0])
        elif len(uses) == 2 and uses[0][1:] == uses[1][1:][::-1]:
            a, b = uses[0][0], uses[1][0]
            adjacent[a].add(b)
            adjacent[b].add(a)
            shared += 1
        else:
            raise ValueError("STEP contains a nonmanifold or inconsistently oriented edge")

    reached, pending = set(), [0]
    while pending:
        face = pending.pop()
        if face not in reached:
            reached.add(face)
            pending.extend(adjacent[face] - reached)
    if len(reached) != len(faces):
        raise ValueError("STEP faces do not form a connected shell")

    triangles = np.concatenate(triangles) if triangles else np.empty((0, 3), dtype=np.int64)
    quads = np.concatenate(quads) if quads else np.empty((0, 4), dtype=np.int64)
    boundary_segments = _check_edge_incidence(triangles, quads, boundary_chains, node_count)
    if not np.isclose(area, sum(face.area for face, _, _ in faces), rtol=1e-8, atol=0.):
        raise ValueError("STEP mesh area differs from CAD")

    return StepShell(np.concatenate(node_blocks), quads, triangles, len(faces),
                     shared, boundary_segments, area, max_edge, method, levels)
