"""Field surrogates: predict the surface pressure (Cp on every boundary face) of a design from its
parameters, as saved per run in results/field.npz (results.surface_field).

The faces differ from design to design (the screen changes shape, the mesh around it is refined
differently), so fields are compared on a common layout:
- the body (bike, rider, helmet) on the faces of a reference design, matched by nearest face in
  position and orientation (a thin part's two sides lie close together but face opposite ways);
- the screen on a grid of its own coordinates: u along the plate from its lower to its upper end,
  v across it (-1 .. 1 at its local edges), and the side (front, back, or the rim around the
  plate's thickness, where the pressure changes fastest).
`Layout.encode` maps a design's field onto the layout, `Layout.decode` maps a layout vector back
onto any design's own faces, so errors and forces are measured where the solver computed them.

POD + GP (`PodGp`): the layout vectors of the training designs are split into their mean and
principal modes (proper orthogonal decomposition); each mode's coefficient is a Gaussian process
of the scaled parameters (suggest.GP). The baseline against which neural fields are judged.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from .suggest import GP

GROUND, SCREEN = 0, 1  # group indices of results.surface_field for the motorbike groups
AREF = 0.75  # reference area of the motorbike force coefficients [m2]


def load(path) -> dict[str, np.ndarray]:
    with np.load(path) as f:
        return {k: f[k] for k in f.files}


def pressure_drag(cp: np.ndarray, normal: np.ndarray, area: np.ndarray, aref: float = AREF) -> float:
    """Pressure part of the drag coefficient: the x component of sum(Cp n A) / Aref (OpenFOAM
    boundary normals point out of the fluid, so this is positive for drag)."""
    return float((cp * normal[:, 0] * area).sum() / aref)


def screen_coords(center: np.ndarray, normal: np.ndarray, bins: int = 12) -> np.ndarray:
    """(u, v, side) per screen face: u in [0, 1] along the plate (in the x-z plane, from the
    lowest to the highest end), v in [-1, 1] across it relative to the local half width, side 0
    for faces facing the oncoming flow (front), 1 for the back, 2 for the rim (normal along the
    plate)."""
    xz = center[:, [0, 2]]
    mid = xz.mean(0)
    _, _, vt = np.linalg.svd(xz - mid, full_matrices=False)
    axis = vt[0] if vt[0][1] >= 0 else -vt[0]  # pointing up
    s = (xz - mid) @ axis
    u = (s - s.min()) / ((s.max() - s.min()) or 1.0)
    # half width as a function of u (the screen narrows towards the top)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.minimum((u * bins).astype(int), bins - 1)
    half = np.array([np.abs(center[idx == b, 1]).max() if (idx == b).any() else np.nan for b in range(bins)])
    ok = ~np.isnan(half)
    half = np.interp((edges[:-1] + edges[1:]) / 2, ((edges[:-1] + edges[1:]) / 2)[ok], half[ok])
    hw = np.interp(u, (edges[:-1] + edges[1:]) / 2, half)
    v = np.clip(center[:, 1] / np.maximum(hw, 1e-9), -1, 1)
    plate_normal = np.array([-axis[1], 0.0, axis[0]])  # perpendicular to the plate in x-z
    if plate_normal[0] < 0:
        plate_normal = -plate_normal  # boundary normals point into the solid: the front's is +x
    along = normal @ plate_normal
    side = np.where(along > 0.5, 0.0, np.where(along < -0.5, 1.0, 2.0))
    return np.c_[u, v, side]


@dataclass
class Layout:
    body_center: np.ndarray  # (M, 3) faces of the reference design (not ground, not screen)
    body_normal: np.ndarray  # (M, 3)
    body_group: np.ndarray  # (M,)
    grid: np.ndarray  # (K, 3): u, v, side of the screen grid
    weight: np.ndarray  # (M + K,) surface area each layout value stands for

    SIDE_WEIGHT = 10.0  # keeps nearest-grid matches on their own side
    NORMAL_WEIGHT = 0.05  # m per unit of normal difference: opposite sides are 0.1 m apart

    @classmethod
    def from_field(cls, f: dict, nu: int = 100, nv: int = 80) -> Layout:
        body = (f["group"] != GROUND) & (f["group"] != SCREEN)
        uu, vv, ss = np.meshgrid(np.linspace(0, 1, nu), np.linspace(-1, 1, nv), [0.0, 1.0, 2.0], indexing="ij")
        grid = np.c_[uu.ravel(), vv.ravel(), ss.ravel()]
        # a screen grid point stands for its side's area of the reference screen, shared evenly
        s = f["group"] == SCREEN
        side = screen_coords(f["center"][s], f["normal"][s])[:, 2] if s.any() else np.zeros(0)
        per = np.array([f["area"][s][side == k].sum() for k in (0, 1, 2)]) / (nu * nv)
        weight = np.r_[f["area"][body].astype(np.float64), per[grid[:, 2].astype(int)]]
        return cls(f["center"][body].astype(np.float64), f["normal"][body].astype(np.float64),
                   f["group"][body].copy(), grid, weight)

    @property
    def size(self) -> int:
        return len(self.body_center) + len(self.grid)

    def _pose(self, center: np.ndarray, normal: np.ndarray) -> np.ndarray:
        return np.c_[center, self.NORMAL_WEIGHT * normal]

    def _scaled(self, uvs: np.ndarray) -> np.ndarray:
        return uvs * np.array([1.0, 0.5, self.SIDE_WEIGHT])

    def encode(self, f: dict) -> np.ndarray:
        """The design's Cp on the layout (nearest face of the same group; nearest screen face in
        screen coordinates)."""
        out = np.empty(self.size)
        for g in np.unique(self.body_group):
            mine = np.flatnonzero(f["group"] == g)
            at = self.body_group == g
            _, j = cKDTree(self._pose(f["center"][mine], f["normal"][mine])).query(
                self._pose(self.body_center[at], self.body_normal[at]))
            out[np.flatnonzero(at)] = f["cp"][mine[j]]
        s = np.flatnonzero(f["group"] == SCREEN)
        if len(s):
            uvs = screen_coords(f["center"][s], f["normal"][s])
            _, j = cKDTree(self._scaled(uvs)).query(self._scaled(self.grid))
            out[len(self.body_center):] = f["cp"][s[j]]
        else:
            out[len(self.body_center):] = np.nan
        return out

    def decode(self, vec: np.ndarray, f: dict) -> np.ndarray:
        """A layout vector as Cp on the design's own faces (ground: NaN)."""
        cp = np.full(len(f["cp"]), np.nan)
        for g in np.unique(self.body_group):
            mine = np.flatnonzero(f["group"] == g)
            at = np.flatnonzero(self.body_group == g)
            _, j = cKDTree(self._pose(self.body_center[at], self.body_normal[at])).query(
                self._pose(f["center"][mine], f["normal"][mine]))
            cp[mine] = vec[at[j]]
        s = np.flatnonzero(f["group"] == SCREEN)
        if len(s):
            uvs = screen_coords(f["center"][s], f["normal"][s])
            _, j = cKDTree(self._scaled(self.grid)).query(self._scaled(uvs))
            cp[s] = vec[len(self.body_center) + j]
        return cp


def field_errors(pred: np.ndarray, f: dict, names: list[str]) -> dict[str, float]:
    """Area-weighted relative L2 error of Cp on the design's faces, overall (not the ground) and
    per group, plus the pressure drag predicted and computed."""
    a, cp = f["area"], f["cp"]
    out = {}
    for g, name in [(None, "all"), *enumerate(names)]:
        m = (f["group"] != GROUND) if g is None else (f["group"] == g)
        if g == GROUND or not m.any():
            continue
        num = np.sqrt((a[m] * (pred[m] - cp[m]) ** 2).sum())
        den = np.sqrt((a[m] * cp[m] ** 2).sum())
        out[name] = float(num / den)
    body = f["group"] != GROUND
    out["cd_pred"] = pressure_drag(pred[body], f["normal"][body], a[body])
    out["cd_true"] = pressure_drag(cp[body], f["normal"][body], a[body])
    return out


class PodGp:
    """Mean + k principal modes of the training fields (area-weighted, so that a mode is as
    important as the surface it covers); one GP per mode coefficient."""

    def __init__(self, energy: float = 0.995, max_modes: int = 30) -> None:
        self.energy, self.max_modes = energy, max_modes

    def fit(self, x: np.ndarray, y: np.ndarray, weight: np.ndarray | None = None, seed: int = 1) -> PodGp:
        self.mean = y.mean(0)
        w = np.sqrt(weight / weight.mean()) if weight is not None else np.ones(y.shape[1])
        _, s, vt = np.linalg.svd((y - self.mean) * w, full_matrices=False)
        share = np.cumsum(s**2) / (s**2).sum()
        self.k = int(min(np.searchsorted(share, self.energy) + 1, self.max_modes, len(x) - 1))
        self.modes = vt[: self.k] / w  # back to plain Cp per layout value
        coef = ((y - self.mean) * w) @ vt[: self.k].T
        rng = np.random.default_rng(seed)
        self.gps = [GP.fit(x, coef[:, j], rng) for j in range(self.k)]
        self.captured = float(share[self.k - 1])
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        coef = np.stack([gp.predict(x)[0] for gp in self.gps], 1)
        return self.mean + coef @ self.modes


# --- the surface of a design that has not been computed ------------------------------------------

def subdivide(v: np.ndarray, t: np.ndarray, max_area: float) -> tuple[np.ndarray, np.ndarray]:
    """Halve triangles across their longest edge until none is larger than max_area, so that a CAD
    surface has about as many faces as the solver's (the T-junctions do not matter here)."""
    pts, t = [np.asarray(v, float)], np.asarray(t)
    n = len(pts[0])
    for _ in range(40):
        p = np.concatenate(pts)
        area = np.linalg.norm(np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]]), axis=1) / 2
        big = area > max_area
        if not big.any():
            break
        tb = t[big]
        # rotate each triangle so that its longest edge runs from corner 0 to corner 1
        e = np.stack([np.linalg.norm(p[tb[:, i]] - p[tb[:, (i + 1) % 3]], axis=1) for i in range(3)], 1)
        r = e.argmax(1)
        tb = np.stack([tb[np.arange(len(tb)), (r + k) % 3] for k in range(3)], 1)
        mid = n + np.arange(len(tb))
        pts.append((p[tb[:, 0]] + p[tb[:, 1]]) / 2)
        n += len(tb)
        t = np.concatenate([t[~big], np.c_[tb[:, 0], mid, tb[:, 2]], np.c_[mid, tb[:, 1], tb[:, 2]]])
    return np.concatenate(pts), t


def triangle_faces(v: np.ndarray, t: np.ndarray, inward: bool = True) -> dict[str, np.ndarray]:
    """center, normal, area per triangle; normals into the solid (as OpenFOAM's boundary faces)
    when the triangles are wound outwards (as CAD tessellations are)."""
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    cr = np.cross(b - a, c - a)
    area = np.linalg.norm(cr, axis=1) / 2
    normal = cr / np.maximum(2 * area, 1e-30)[:, None]
    return {"center": ((a + b + c) / 3).astype(np.float32), "area": area.astype(np.float32),
            "normal": (-normal if inward else normal).astype(np.float32)}


def design_surface(reference: dict, screen: tuple[np.ndarray, np.ndarray]) -> dict[str, np.ndarray]:
    """The faces of a new design: the reference design's body (and ground) with its screen replaced
    by the new one (CAD vertices and triangles, wound outwards), split to faces about as large as
    the solver's (twice the median screen face of the reference), so a field model can predict on
    it without meshing."""
    s = reference["group"] == SCREEN
    max_area = 2 * float(np.median(reference["area"][s])) if s.any() else 1.5e-4
    screen = triangle_faces(*subdivide(*screen, max_area))
    keep = ~s
    out = {k: np.concatenate([reference[k][keep], screen[k]]) for k in ("center", "normal", "area")}
    out["group"] = np.concatenate([reference["group"][keep], np.full(len(screen["area"]), SCREEN, np.uint8)])
    out["cp"] = np.full(len(out["area"]), np.nan, np.float32)
    out["groups"] = reference["groups"]
    return out


# --- neural fields (Transolver-lite, trained by field_worker.py, evaluated here with numpy) ---------

N_FEATURES = 16  # position 3, normal 3, group one-hot 4 (screen, helmet, rider, bike), params 5, distance 1


def face_features(f: dict, x: np.ndarray) -> np.ndarray:
    """Per-face inputs of a neural field for the faces of f that are not ground: position,
    normal, group one-hot, the design's scaled parameters (x, same for every face) and the
    distance to the nearest screen face."""
    keep = f["group"] != GROUND
    c, n, g = f["center"][keep], f["normal"][keep], f["group"][keep]
    scr = f["center"][f["group"] == SCREEN]
    dist = cKDTree(scr).query(c)[0] if len(scr) else np.ones(len(c))
    return np.c_[c, n, np.eye(5)[g][:, 1:], np.repeat(np.asarray(x, float)[None], len(c), 0), dist].astype(np.float32)


def _layer_norm(h, w, b, eps=1e-5):
    mu = h.mean(-1, keepdims=True)
    var = ((h - mu) ** 2).mean(-1, keepdims=True)
    return (h - mu) / np.sqrt(var + eps) * w + b


def _gelu(h):
    from scipy.special import erf
    return 0.5 * h * (1 + erf(h / np.sqrt(2)))


def _softmax(h, axis):
    h = h - h.max(axis, keepdims=True)
    e = np.exp(h)
    return e / e.sum(axis, keepdims=True)


class NeuralField:
    """A trained Transolver-lite (weights as exported by field_worker.py) evaluated with numpy:
    the API needs no PyTorch to predict."""

    def __init__(self, w: dict[str, np.ndarray]) -> None:
        self.w = {k: np.asarray(v, np.float32) for k, v in w.items()
                  if np.asarray(v).dtype.kind in "fiu" and not k.startswith("pred_")}
        self.heads = int(self.w["heads"])
        self.layers = sum(1 for k in self.w if k.startswith("blocks.") and k.endswith(".n1.weight"))

    def _lin(self, h, name):
        return h @ self.w[name + ".weight"].T + self.w[name + ".bias"]

    def predict(self, feats: np.ndarray) -> np.ndarray:
        w = self.w
        h = (feats - w["x_mu"]) / w["x_sd"]
        h = self._lin(_gelu(self._lin(h, "pre.0")), "pre.2")
        n, dim = h.shape
        dh = dim // self.heads
        for i in range(self.layers):
            p = f"blocks.{i}."
            z = _layer_norm(h, w[p + "n1.weight"], w[p + "n1.bias"])
            f = self._lin(z, p + "att.inp").reshape(n, self.heads, dh).transpose(1, 0, 2)  # H N dh
            s = _softmax((f @ w[p + "att.slice.weight"].T + w[p + "att.slice.bias"])
                         / np.maximum(w[p + "att.temp"].reshape(self.heads, 1, 1), 0.05), -1)  # H N M
            tok = (s.transpose(0, 2, 1) @ f) / (s.sum(1)[:, :, None] + 1e-5)  # H M dh
            q, k, v = np.split(tok @ w[p + "att.qkv.weight"].T, 3, axis=-1)
            tok = _softmax(q @ k.transpose(0, 2, 1) / np.sqrt(dh), -1) @ v
            y = (s @ tok).transpose(1, 0, 2).reshape(n, dim)
            h = h + self._lin(y, p + "att.out")
            z = _layer_norm(h, w[p + "n2.weight"], w[p + "n2.bias"])
            h = h + self._lin(_gelu(self._lin(z, p + "mlp.0")), p + "mlp.2")
        h = _layer_norm(h, w["head.0.weight"], w["head.0.bias"])
        return self._lin(h, "head.1")[:, 0] * float(w["y_sd"]) + float(w["y_mu"])
