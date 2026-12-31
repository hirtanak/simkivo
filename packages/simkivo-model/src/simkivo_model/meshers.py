"""The choice of the shell mesher: Gmsh (default) or MeshNavo (optional extra `meshnavo`).

Importing this module loads neither of them.
"""

from __future__ import annotations

import re
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .mesh import ShellMesh

Mesher = Literal["gmsh", "meshnavo"]
MESHNAVO_VERSIONS = ">=0.5.0,<0.6"  # as in pyproject.toml


def _installed(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def mesher_versions(mesher: str = "gmsh") -> dict[str, str | None]:
    """Installed versions that decide a case's mesh: Gmsh, and MeshNavo for the cases that use it."""
    out = {"gmsh": _installed("gmsh")}
    if mesher == "meshnavo":
        out["meshnavo"] = _installed("meshnavo")
    return out


def require_meshnavo() -> str:
    """The installed MeshNavo version; ValueError when it is missing or not supported."""
    found = _installed("meshnavo")
    if found is None:
        raise ValueError("the mesher 'meshnavo' is not installed: run `uv sync --group meshnavo` in the Simkivo "
                         "directory (or install simkivo-model[meshnavo]), or use the mesher 'gmsh'")
    if not re.fullmatch(r"0\.5\.\d+(\.post\d+)?", found):  # no pre-releases
        raise ValueError(f"MeshNavo {found} is not supported (needs {MESHNAVO_VERSIONS}): "
                         "run `uv sync --group meshnavo`, or use the mesher 'gmsh'")
    return found


def mesh_step_shell(step_path: str | Path, size: float, mesher: str = "gmsh") -> tuple[ShellMesh, dict[str, Any]]:
    """Mesh a STEP mid-surface with elements of about `size` mm -> (mesh, facts for the build info)."""
    from .mesh import ShellMesh, mesh_shell

    if mesher == "gmsh":
        mesh, info = mesh_shell(step_path, size), {}
    elif mesher == "meshnavo":
        require_meshnavo()
        from .step_shell import read_step_shell

        s = read_step_shell(step_path, size)
        mesh = ShellMesh(s.nodes, s.quads, s.triangles)
        info = {"step_shell": {"faces": s.faces, "shared_edges": s.shared_edges,
                               "boundary_segments": s.boundary_segments, "area_mm2": s.area_mm2,
                               "levels": s.levels}}
    else:
        raise ValueError(f"unknown mesher {mesher!r} (gmsh or meshnavo)")
    return mesh, {"mesher": mesher, "mesher_versions": mesher_versions(mesher), **info}
