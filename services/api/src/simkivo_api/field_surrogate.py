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
