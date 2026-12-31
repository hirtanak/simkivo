"""The shell mesh every mesher returns and the deck writer reads (loads no mesher)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class ShellMesh:
    nodes: np.ndarray  # (N, 3) coordinates; node id = index + 1
    quads: np.ndarray  # (Q, 4) 1-based node ids
    trias: np.ndarray  # (T, 3) 1-based node ids

    @property
    def n_elements(self) -> int:
        return len(self.quads) + len(self.trias)

    def quality(self) -> dict[str, float]:
        """Simple metrics for the report: element edge lengths and quad share."""
        edges = []
        for conn in (self.quads, self.trias):
            if len(conn):
                pts = self.nodes[conn - 1]
                edges.append(np.linalg.norm(pts - np.roll(pts, -1, axis=1), axis=2).ravel())
        e = np.concatenate(edges)
        return {
            "nodes": len(self.nodes),
            "elements": self.n_elements,
            "quad_ratio": len(self.quads) / max(self.n_elements, 1),
            "edge_min": float(e.min()),
            "edge_mean": float(e.mean()),
            "edge_max": float(e.max()),
        }
