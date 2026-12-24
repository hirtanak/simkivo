"""Convert reported values to the units of a case quantity (SI; % and - as is)."""

from __future__ import annotations

import re

# unit -> (dimension, factor to SI)
UNITS: dict[str, tuple[str, float]] = {
    "m": ("length", 1.0), "mm": ("length", 1e-3), "cm": ("length", 1e-2), "µm": ("length", 1e-6),
    "um": ("length", 1e-6),
    "n": ("force", 1.0), "kn": ("force", 1e3), "mn": ("force", 1e6),
    "pa": ("pressure", 1.0), "kpa": ("pressure", 1e3), "mpa": ("pressure", 1e6), "gpa": ("pressure", 1e9),
    "bar": ("pressure", 1e5),
    "%": ("percent", 1.0), "percent": ("percent", 1.0),
    "-": ("none", 1.0), "": ("none", 1.0), "1": ("none", 1.0), "dimensionless": ("none", 1.0),
    "kg": ("mass", 1.0), "lb": ("mass", 0.45359237), "lbs": ("mass", 0.45359237), "lbm": ("mass", 0.45359237),
    # drag counts: 1 count = a drag coefficient of 1e-4 (a bare coefficient converts below)
    "counts": ("drag", 1.0), "count": ("drag", 1.0), "drag counts": ("drag", 1.0), "cts": ("drag", 1.0),
    "n·m": ("moment", 1.0), "nm": ("moment", 1.0), "n m": ("moment", 1.0), "n*m": ("moment", 1.0),
}


def _key(unit: str | None) -> str:
    u = (unit or "").strip().lower().replace("μ", "µ")
    return re.sub(r"\s+", " ", u)


def convert(value: float, unit: str | None, target: str) -> float | None:
    """value in `unit` -> value in `target`; None if the units do not match in dimension."""
    src, dst = UNITS.get(_key(unit)), UNITS.get(_key(target))
    if src is None or dst is None:
        return None
    if dst[0] == "drag" and src[0] == "none":
        return value * 1e4 / dst[1]  # a drag coefficient
    if src[0] != dst[0]:
        # a bare number for a dimensionless quantity is fine; anything else is a unit error
        return None
    return value * src[1] / dst[1]
