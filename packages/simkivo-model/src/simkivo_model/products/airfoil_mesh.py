"""Structured C-meshes around a 2D airfoil with a sharp trailing edge, for RANS (SU2 format), in
a family of levels.

The surface is a cubic spline through the given closed loop (from the trailing edge round to it
again), sampled with points clustered at the leading and trailing edges. A wake cut runs from the
trailing edge downstream to the farfield, with cells growing from the trailing-edge spacing. The
mesh lines leave the wall and the wake cut along the normal with geometric growth (first spacing
for y+ ~ 1) and bend, beyond the boundary layer, towards the outer boundary: a half circle of
radius `farfield` chords around the trailing edge in front, straight lines y = +-farfield behind.
The two sides of the wake cut share their nodes. Level k has 2**(k/2) times the points of level 0
in each direction, so successive levels refine by sqrt(2) (for a grid-convergence index).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy.interpolate import CubicSpline

BLEND = (0.05, 5.0)  # chords: lines along the normal below, towards the outer boundary beyond
SMOOTH = 30  # passes of smoothing of the line directions on level 0
SMOOTHED = (1e-3, 0.05)  # chords: exact normals below, smoothed directions beyond
TE_FAN = 4  # columns on each side of the trailing edge over which the wall directions turn
WAKE_SPACING = 0.002  # first spacing off the wake cut per chord behind the trailing edge


def _spline(loop: np.ndarray) -> tuple[CubicSpline, CubicSpline]:
    """x(s), y(s), s in [0, 1] along the loop from the trailing edge round to it again."""
    pts = np.vstack([loop, loop[:1]])
    d = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1))]
    s = d / d[-1]
    return CubicSpline(s, pts[:, 0]), CubicSpline(s, pts[:, 1])


def _cluster(m: int, a: float, b: float, beta: float = 2.6) -> np.ndarray:
    """m + 1 points on [a, b], clustered at both ends (tanh)."""
    t = np.linspace(0, 1, m + 1)
    u = 0.5 * (1 + np.tanh(beta * (t - 0.5)) / np.tanh(beta / 2))
    return a + (b - a) * u


def _growth(h0: float, total: float, n: int) -> float:
    """Ratio r with h0 (r^n - 1) / (r - 1) = total (r >= 1)."""
    if h0 * n >= total:
        return 1.0
    lo, hi = 1.0 + 1e-12, 3.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if h0 * (mid**n - 1) / (mid - 1) < total:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def _steps(h0: float, total: float, n: int) -> np.ndarray:
    """n + 1 positions from 0 to total, first step h0, geometric growth."""
    r = _growth(h0, total, n)
    d = np.r_[0.0, np.cumsum(h0 * r ** np.arange(n))]
    return d * total / d[-1]


def sizes(level: int, n_surface0: int = 128, n_normal0: int = 48, n_wake0: int = 24) -> tuple[int, int, int]:
    f = 2 ** (level / 2)
    return round(n_surface0 * f / 2) * 2, round(n_normal0 * f), round(n_wake0 * f)


def build(loop: np.ndarray, level: int = 2, first_spacing: float = 2e-6, farfield: float = 100.0,
          wake_spacing: float = WAKE_SPACING, **counts: int) -> dict:
    """The C-mesh: points (nj, nc, 2) by row j (0 = wall and wake cut) and column c (lower wake
    from the outflow, lower surface, upper surface, upper wake to the outflow), and the counts."""
    ns, nj, nw = sizes(level, **counts)
    sx, sy = _spline(loop)
    knots = sx.x
    s_le = float(knots[np.argmin(sx(knots))])
    upper_first = sy(0.5 * s_le) > sy(0.5 * (1 + s_le))
    # surface from the trailing edge along the lower side to the leading edge, then the upper side
    half = ns // 2
    if upper_first:
        s_lower = _cluster(half, s_le, 1.0)[::-1]      # 1.0 (TE) -> s_le
        s_upper = _cluster(ns - half, 0.0, s_le)[::-1]  # s_le -> 0.0 (TE)
    else:
        s_lower = _cluster(half, 0.0, s_le)
        s_upper = _cluster(ns - half, s_le, 1.0)
    s = np.r_[s_lower, s_upper[1:]]  # TE ... LE ... TE (both ends the same point)
    wall = np.c_[sx(s), sy(s)]
    tang = np.c_[sx(s, 1), sy(s, 1)] * (-1 if upper_first else 1)
    tang /= np.linalg.norm(tang, axis=1)[:, None]
    normal = np.c_[tang[:, 1], -tang[:, 0]]
    if normal[len(s) // 2 - 1, 0] > 0:  # at the leading edge the outward normal points upstream
        normal = -normal
    te = wall[0].copy()
    wall[-1] = te
    h_te = float(np.linalg.norm(wall[1] - wall[0]))
    xw = te[0] + _steps(h_te, farfield, nw)[1:]  # wake points downstream of the trailing edge
    wake = np.c_[xw, np.full(nw, te[1])]
    # the trailing-edge columns leave between the surface normal and the wake normal
    normal[0] = normal[0] + np.array([0.0, -1.0])
    normal[-1] = normal[-1] + np.array([0.0, 1.0])
    normal /= np.linalg.norm(normal, axis=1)[:, None]
    base = np.vstack([wake[::-1], wall, wake])
    exact = np.vstack([np.tile([0.0, -1.0], (nw, 1)), normal, np.tile([0.0, 1.0], (nw, 1))])
    # at the trailing-edge corner the directions jump from the surface normal to the wake normal:
    # spread the turn over a few columns on each side so the first lines do not converge
    w = TE_FAN
    for te_col in (nw, len(base) - 1 - nw):
        sl = slice(te_col - w, te_col + w + 1)
        for _ in range(4 * w * w):
            seg = exact[sl].copy()
            seg[1:-1] = 0.5 * seg[1:-1] + 0.25 * (seg[:-2] + seg[2:])
            exact[sl] = seg / np.linalg.norm(seg, axis=1)[:, None]
    # smoothed line directions along the C-line: near the trailing edge the surface normals tilt
    # downstream more than their neighbours, and lines along them would cross further out
    nrm = exact.copy()
    for _ in range(round(SMOOTH * 2 ** level)):  # the same physical length on every level
        nrm[1:-1] = 0.5 * nrm[1:-1] + 0.25 * (nrm[:-2] + nrm[2:])
        nrm /= np.linalg.norm(nrm, axis=1)[:, None]
    # outer boundary: below / above the wake straight lines, around the airfoil a half circle
    u = np.linspace(0.0, 1.0, len(wall))  # lower TE (0) -> LE (0.5) -> upper TE (1)
    phi = -np.pi / 2 - np.pi * u
    front = te + farfield * np.c_[np.cos(phi), np.sin(phi)]
    target = np.vstack([np.c_[wake[::-1, 0], np.full(nw, te[1] - farfield)], front,
                        np.c_[wake[:, 0], np.full(nw, te[1] + farfield)]])
    # first spacing per column: the wall's on the airfoil; along the wake cut it grows with the
    # distance behind the trailing edge (cells chords long and 1e-6 thick make the solver stiff)
    behind = np.maximum(base[:, 0] - te[0], 0.0) * (np.arange(len(base)) < nw) \
        + np.maximum(base[:, 0] - te[0], 0.0) * (np.arange(len(base)) > len(base) - 1 - nw)
    h0 = first_spacing + wake_spacing * behind
    dist = np.stack([_steps(h, farfield, nj - 1) for h in h0], axis=1)  # (nj, columns)
    reach = np.linalg.norm(target - base, axis=1)
    toward = (target - base) / reach[:, None]

    def ramp(d: np.ndarray, lo: float, hi: float) -> np.ndarray:  # smoothstep in log distance
        t = np.clip((np.log(np.maximum(d, 1e-12)) - np.log(lo)) / (np.log(hi) - np.log(lo)), 0.0, 1.0)
        return (t * t * (3 - 2 * t))[:, None]

    # march outwards from the wall: exact normals first (orthogonal first cells), then the smoothed
    # directions; far out, blend the position onto the straight line to the column's target
    pts = np.empty((nj, len(base), 2))
    marched = base.copy()
    pts[0] = base
    scale = reach / farfield  # each column's path is as long as its distance to the target
    for j in range(1, nj):
        a = ramp(0.5 * (dist[j - 1] + dist[j]), *SMOOTHED)
        step = (1 - a) * exact + a * nrm
        step /= np.linalg.norm(step, axis=1)[:, None]
        marched = marched + step * (dist[j] - dist[j - 1])[:, None]
        straight = base + toward * (dist[j] * scale)[:, None]
        b = ramp(dist[j], *BLEND)
        pts[j] = (1 - b) * marched + b * straight
    return {"points": pts, "surface": len(wall) - 1, "normal": nj, "wake": nw, "kind": "c"}


def build_o(loop: np.ndarray, level: int = 2, first_spacing: float = 2e-6, farfield: float = 100.0) -> dict:
    """An O-mesh for comparison (LLM bench scenario E2): a single grid line leaves the sharp
    trailing edge, so the wake behind it is covered by a fan of large cells. Same surface
    sampling and normal growth as the C-mesh; points (nj, ni, 2), periodic in i."""
    ns, nj, _ = sizes(level)
    sx, sy = _spline(loop)
    knots = sx.x
    s_le = float(knots[np.argmin(sx(knots))])
    half = ns // 2
    s = np.r_[_cluster(half, 0.0, s_le)[:-1], _cluster(ns - half, s_le, 1.0)[:-1]]
    wall = np.c_[sx(s), sy(s)]
    tang = np.c_[sx(s, 1), sy(s, 1)]
    tang /= np.linalg.norm(tang, axis=1)[:, None]
    normal = np.c_[tang[:, 1], -tang[:, 0]]
    if normal[half, 0] > 0:
        normal = -normal
    normal[0] = np.array([1.0, 0.0])  # the trailing-edge corner: along the bisector
    # far away the lines run radially, at angles monotone in the surface parameter
    centre = np.array([0.5, 0.0])
    theta = np.where(s <= s_le, np.pi * s / s_le, np.pi + np.pi * (s - s_le) / (1 - s_le))
    radial = np.c_[np.cos(theta), np.sin(theta)]
    radius = np.linalg.norm(wall - centre, axis=1)
    dist = _steps(first_spacing, farfield, nj - 1)
    pts = np.empty((nj, ns, 2))
    for j, d in enumerate(dist):
        t = np.clip((np.log(max(d, 1e-12)) - np.log(BLEND[0])) / (np.log(BLEND[1]) - np.log(BLEND[0])), 0, 1)
        b = t * t * (3 - 2 * t)
        pts[j] = (1 - b) * (wall + normal * d) + b * (centre + radial * (radius + d)[:, None])
    ring = pts[-1] - centre
    pts[-1] = centre + ring / np.linalg.norm(ring, axis=1)[:, None] * farfield
    return {"points": pts, "surface": ns, "normal": nj, "wake": 0, "kind": "o"}


def write_su2_o(mesh: dict, path: Path, wall: str = "AIRFOIL", far: str = "FARFIELD") -> dict:
    """SU2 file of an O-mesh (build_o): quads closing round in i."""
    pts = mesh["points"]
    nj, ni, _ = pts.shape
    def idx(j: int, i: int) -> int:
        return j * ni + (i % ni)
    closed = np.concatenate([pts, pts[:, :1]], axis=1)
    areas = cell_areas(closed)
    sign = 1 if np.median(areas) > 0 else -1
    out = ["NDIME= 2", f"NELEM= {(nj - 1) * ni}"]
    for e, (j, i) in enumerate((j, i) for j in range(nj - 1) for i in range(ni)):
        q = [idx(j, i), idx(j, i + 1), idx(j + 1, i + 1), idx(j + 1, i)]
        out.append(f"9 {' '.join(map(str, q if sign > 0 else q[::-1]))} {e}")
    out.append(f"NPOIN= {nj * ni}")
    out += [f"{x:.12e} {y:.12e} {k}" for k, (x, y) in enumerate(pts.reshape(-1, 2))]
    out += ["NMARK= 2", f"MARKER_TAG= {wall}", f"MARKER_ELEMS= {ni}"]
    out += [f"3 {idx(0, i)} {idx(0, i + 1)}" for i in range(ni)]
    out += [f"MARKER_TAG= {far}", f"MARKER_ELEMS= {ni}"]
    out += [f"3 {idx(nj - 1, i)} {idx(nj - 1, i + 1)}" for i in range(ni)]
    path.write_text("\n".join(out) + "\n")
    return {"nodes": nj * ni, "cells": (nj - 1) * ni, "surface_points": ni, "normal_points": nj,
            "wake_points": 0, "inverted_cells": int(np.sum(areas * sign <= 0))}


def plot(mesh: dict, path: Path) -> None:
    """Three views of the mesh as one PNG: around the airfoil, at the trailing edge, the domain."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    pts = mesh["points"]
    if mesh.get("kind") == "o":  # close the rings for drawing
        pts = np.concatenate([pts, pts[:, :1]], axis=1)
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.6))
    views = [((-0.3, 1.5), (-0.5, 0.5), "around the airfoil"),
             ((0.95, 1.06), (-0.03, 0.03), "trailing edge"),
             ((-12, 25), (-15, 15), "near field")]
    for ax, (xl, yl, title) in zip(axes, views, strict=True):
        for row in pts:
            ax.plot(row[:, 0], row[:, 1], lw=0.3, color="black")
        for c in range(pts.shape[1]):
            ax.plot(pts[:, c, 0], pts[:, c, 1], lw=0.3, color="tab:blue")
        ax.set_xlim(*xl)
        ax.set_ylim(*yl)
        ax.set_aspect("equal")
        ax.set_title(title)
    fig.savefig(path, dpi=100, bbox_inches="tight")
    plt.close(fig)


def _node_ids(nj: int, nc: int, nw: int) -> np.ndarray:
    """Node number of (j, c); on row 0 the two sides of the wake cut and the two trailing-edge
    columns share their nodes."""
    ids = -np.ones((nj, nc), int)
    k = 0
    for c in range(nc):  # row 0: the lower wake and the lower trailing edge own the shared nodes
        mirror = nc - 1 - c
        if c > nc - 1 - (nw + 1):  # upper trailing edge and upper wake: the lower side's node
            ids[0, c] = ids[0, mirror]
        else:
            ids[0, c] = k
            k += 1
    for j in range(1, nj):
        ids[j] = np.arange(k, k + nc)
        k += nc
    return ids


def cell_areas(pts: np.ndarray) -> np.ndarray:
    """Signed areas of the quads (j, c) -> (j, c+1) -> (j+1, c+1) -> (j+1, c)."""
    a, b, c, d = pts[:-1, :-1], pts[:-1, 1:], pts[1:, 1:], pts[1:, :-1]
    x = np.stack([a[..., 0], b[..., 0], c[..., 0], d[..., 0]])
    y = np.stack([a[..., 1], b[..., 1], c[..., 1], d[..., 1]])
    return 0.5 * np.sum(x * np.roll(y, -1, axis=0) - np.roll(x, -1, axis=0) * y, axis=0)


def write_su2(mesh: dict, path: Path, wall: str = "AIRFOIL", far: str = "FARFIELD") -> dict:
    pts = mesh["points"]
    nj, nc, _ = pts.shape
    nw = mesh["wake"]
    ids = _node_ids(nj, nc, nw)
    areas = cell_areas(pts)
    sign = 1 if np.median(areas) > 0 else -1
    out = ["NDIME= 2", f"NELEM= {(nj - 1) * (nc - 1)}"]
    e = 0
    for j in range(nj - 1):
        for c in range(nc - 1):
            q = [ids[j, c], ids[j, c + 1], ids[j + 1, c + 1], ids[j + 1, c]]
            if sign < 0:
                q = q[::-1]
            out.append(f"9 {q[0]} {q[1]} {q[2]} {q[3]} {e}")
            e += 1
    n_nodes = int(ids.max()) + 1
    xy = np.empty((n_nodes, 2))
    xy[ids.ravel()] = pts.reshape(-1, 2)
    out.append(f"NPOIN= {n_nodes}")
    out += [f"{x:.12e} {y:.12e} {k}" for k, (x, y) in enumerate(xy)]
    surf = [(ids[0, c], ids[0, c + 1]) for c in range(nw, nc - 1 - nw)]
    outer = ([(ids[nj - 1, c], ids[nj - 1, c + 1]) for c in range(nc - 1)]
             + [(ids[j, 0], ids[j + 1, 0]) for j in range(nj - 1)]
             + [(ids[j, nc - 1], ids[j + 1, nc - 1]) for j in range(nj - 1)])
    out += ["NMARK= 2", f"MARKER_TAG= {wall}", f"MARKER_ELEMS= {len(surf)}"]
    out += [f"3 {a} {b}" for a, b in surf]
    out += [f"MARKER_TAG= {far}", f"MARKER_ELEMS= {len(outer)}"]
    out += [f"3 {a} {b}" for a, b in outer]
    path.write_text("\n".join(out) + "\n")
    return {"nodes": n_nodes, "cells": (nj - 1) * (nc - 1), "surface_points": mesh["surface"],
            "normal_points": nj, "wake_points": nw, "inverted_cells": int(np.sum(areas * sign <= 0)),
            "first_spacing": float(np.linalg.norm(pts[1, nw + 1:nc - nw - 1] - pts[0, nw + 1:nc - nw - 1], axis=1).min())}


def read_su2_wall(path: Path, marker: str = "AIRFOIL") -> np.ndarray:
    """The ordered loop of a 2D SU2 mesh's wall marker, starting at the trailing edge (largest x),
    upper surface first."""
    lines = Path(path).read_text().splitlines()
    k = next(i for i, ln in enumerate(lines) if ln.startswith("NPOIN"))
    n = int(lines[k].split("=")[1].split()[0])
    pts = np.array([[float(v) for v in lines[k + 1 + i].split()[:2]] for i in range(n)])
    m = next(i for i, ln in enumerate(lines) if ln.replace(" ", "") == f"MARKER_TAG={marker}")
    ne = int(lines[m + 1].split("=")[1])
    nxt = {}
    for i in range(ne):
        a, b = (int(v) for v in lines[m + 2 + i].split()[1:3])
        nxt[a] = b
    start = max(nxt, key=lambda p: pts[p, 0])
    loop = [start]
    while (c := nxt[loop[-1]]) != start:
        loop.append(c)
    xy = pts[loop]
    if xy[1, 1] < xy[-1, 1]:  # make the upper surface come first
        xy = np.vstack([xy[:1], xy[:0:-1]])
    return xy
