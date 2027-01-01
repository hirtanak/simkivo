"""The choice of the shell mesher: MeshNavo (default; the extra `meshnavo`) or Gmsh (in the separate
GPL package simkivo-gmsh, installed only on request).

Importing this module loads neither of them, and a case loads only the one it uses.
"""

from __future__ import annotations

import functools
import re
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, get_args

if TYPE_CHECKING:
    from .shell_mesh import ShellMesh

Mesher = Literal["meshnavo", "gmsh"]
DEFAULT: Mesher = "meshnavo"
MESHNAVO_VERSIONS = ">=0.5.0,<0.6"  # as in pyproject.toml


class MesherUnavailable(ValueError):
    """This installation cannot mesh the case: missing, unsupported or not working."""


def _installed(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def installed(package: str) -> str | None:
    """The installed version of a package, None without it."""
    return _installed(package)


def mesher_versions(mesher: str | None = DEFAULT) -> dict[str, str | None]:
    """The installed version of the mesher a case uses (None: a case that uses neither)."""
    return {mesher: _installed(mesher)} if mesher else {}


def problem(mesher: str) -> str | None:
    """Why cases with this mesher cannot be built in this installation; None when they can."""
    try:
        _require(mesher)
        _probe(mesher, _installed(mesher))
    except ValueError as e:
        return str(e)
    return None


def _require(mesher: str) -> None:
    if mesher not in get_args(Mesher):
        raise ValueError(f"unknown mesher {mesher!r} (gmsh or meshnavo)")
    require_gmsh() if mesher == "gmsh" else require_meshnavo()


# load the adapter and mesh one square with the library behind it
_TRY = {
    "gmsh": """import simkivo_gmsh.shell, gmsh
gmsh.initialize(["gmsh", "-v", "0"], readConfigFiles=False)
gmsh.model.occ.addRectangle(0, 0, 0, 1, 1)
gmsh.model.occ.synchronize()
gmsh.model.mesh.generate(2)
assert len(gmsh.model.mesh.getElements(2)[1][0])
gmsh.finalize()""",
    "meshnavo": """import meshnavo, simkivo_model.step_shell
square = [(0., 0.), (1., 0.), (1., 1.), (0., 1.)]
assert len(meshnavo.polygon(square, [1, 2, 3, 4], levels=1, recombine=True).nodes)""",
}


@functools.cache  # a working mesher is tried once per version; one that fails, each time
def _probe(mesher: str, found: str | None) -> None:
    """Load the mesher and make a tiny mesh in a process of its own: a missing system library or an extension built for another
    platform shows only there. Not in this process, because of the import order on macOS (load_mesher)."""
    try:
        r = subprocess.run([sys.executable, "-c", _TRY[mesher]], capture_output=True, text=True, timeout=60, check=False)
        why = (r.stderr.strip().splitlines() or [f"exit code {r.returncode}"])[-1] if r.returncode else None
    except subprocess.TimeoutExpired:
        why = "it did not load within 60 s"
    if why:
        raise MesherUnavailable(f"the mesher {mesher!r} {found} is installed but does not work here: {why}")


def require_gmsh() -> None:
    """ValueError when the package that meshes with Gmsh is not installed."""
    if find_spec("simkivo_gmsh") is None or _installed("gmsh") is None:
        raise MesherUnavailable("this case is meshed with Gmsh, which is not installed. Gmsh is GPL/AGPL software and is "
                         "left out on purpose; to add it for your own use, run `uv sync --group gmsh` in the "
                         "Simkivo directory (package simkivo-gmsh; see docs/compliance/licensing-0.9.0.md)")


def require_meshnavo() -> str:
    """The installed MeshNavo version; ValueError when it is missing or not supported."""
    found = _installed("meshnavo")
    if found is None:
        raise MesherUnavailable("the mesher 'meshnavo' is not installed: run `uv sync` in the Simkivo "
                         "directory (or install simkivo-model[meshnavo])")
    if not re.fullmatch(r"0\.5\.\d+(\.post\d+)?", found):  # no pre-releases
        raise MesherUnavailable(f"MeshNavo {found} is not supported (needs {MESHNAVO_VERSIONS}): "
                         "run `uv sync`")
    return found


def load_mesher(mesher: str) -> None:
    """Call before CadQuery is loaded: Gmsh 5.0.0 crashes on macOS when CadQuery came first (see
    simkivo_gmsh.shell). There that order is an error here instead of a crash, e.g. for a Gmsh case after a
    MeshNavo case in one process. ValueError when the chosen mesher is missing or not supported."""
    _require(mesher)
    if mesher == "gmsh":
        if sys.platform == "darwin" and "OCP" in sys.modules and "gmsh" not in sys.modules:
            raise RuntimeError("Gmsh must be loaded before CadQuery on macOS: build this case in a new process, "
                               "or import simkivo_gmsh.shell first")
        import simkivo_gmsh.shell  # noqa: F401


def mesh_step_shell(step_path: str | Path, size: float, mesher: str = DEFAULT) -> tuple[ShellMesh, dict[str, Any]]:
    """Mesh a STEP mid-surface with elements of about `size` mm -> (mesh, facts for the build info)."""
    from .shell_mesh import ShellMesh

    load_mesher(mesher)
    if mesher == "gmsh":
        from simkivo_gmsh.shell import mesh_shell

        mesh, info = mesh_shell(step_path, size), {}
    else:
        from .step_shell import read_step_shell

        s = read_step_shell(step_path, size)
        mesh = ShellMesh(s.nodes, s.quads, s.triangles)
        info = {"step_shell": {"faces": s.faces, "shared_edges": s.shared_edges,
                               "boundary_segments": s.boundary_segments, "area_mm2": s.area_mm2,
                               "method": s.method, "levels": s.levels}}
    return mesh, {"mesher": mesher, "mesher_versions": mesher_versions(mesher), **info}
