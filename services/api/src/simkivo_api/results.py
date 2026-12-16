"""Convert solver VTK output into a compact triangle-mesh JSON for the browser viewer.

Format (arrays are base64 little-endian):
  {"units", "indices": u32, "frames": [{"label", "positions": f32}],
   "fields": {name: {"kind": "sequential"|"diverging", "unit", "range": [lo, hi],
                     "frames": [f32 per vertex]}}}
All frames share `indices` (same topology); positions change per frame. A frame without
"positions" reuses the previous frame's (static surfaces such as CFD planes).
"""

from __future__ import annotations

import base64
import re
from pathlib import Path

import numpy as np
import vtk
from vtk.util.numpy_support import vtk_to_numpy

# decimation warns about every degenerate triangle of sampled iso-surfaces
vtk.vtkObject.GlobalWarningDisplayOff()


def _b64(a: np.ndarray, dtype: str) -> str:
    return base64.b64encode(np.ascontiguousarray(a, dtype=dtype).tobytes()).decode()


def _surface(reader_output) -> vtk.vtkPolyData:
    surf = vtk.vtkDataSetSurfaceFilter()
    surf.SetInputData(reader_output)
    tri = vtk.vtkTriangleFilter()
    tri.SetInputConnection(surf.GetOutputPort())
    c2p = vtk.vtkCellDataToPointData()
    c2p.SetInputConnection(tri.GetOutputPort())
    c2p.PassCellDataOn()
    c2p.Update()
    return c2p.GetOutput()


def _arrays(poly: vtk.vtkPolyData) -> tuple[np.ndarray, np.ndarray, dict[str, np.ndarray]]:
    pts = vtk_to_numpy(poly.GetPoints().GetData()).astype(np.float32)
    polys = vtk_to_numpy(poly.GetPolys().GetConnectivityArray()).astype(np.uint32)
    fields = {}
    pd = poly.GetPointData()
    for i in range(pd.GetNumberOfArrays()):
        arr = pd.GetArray(i)
        if arr is not None and arr.GetNumberOfComponents() == 1:
            fields[arr.GetName()] = vtk_to_numpy(arr).astype(np.float32)
    return pts, polys, fields


def _field_meta(name: str) -> tuple[str, str, str] | None:
    """(display name, kind, unit) for fields worth showing; None to skip."""
    n = name.lower()
    if "plastic_strain" in n:
        return "Plastic strain", "sequential", ""
    if "thick" in n:
        return "Thickness", "sequential", "mm"
    if n == "cp":
        return "Cp", "diverging", ""
    return None


def _structural(grid):
    """Drop helper geometry anim_to_vtk appends (rigid walls): those cells have ELEMENT_ID 0."""
    if grid.GetCellData().GetArray("ELEMENT_ID") is None:
        return grid
    th = vtk.vtkThreshold()
    th.SetInputData(grid)
    th.SetInputArrayToProcess(0, 0, 0, vtk.vtkDataObject.FIELD_ASSOCIATION_CELLS, "ELEMENT_ID")
    th.SetLowerThreshold(1)
    th.SetUpperThreshold(2**31 - 1)
    th.SetThresholdFunction(vtk.vtkThreshold.THRESHOLD_BETWEEN)
    th.Update()
    return th.GetOutput()


def crash_mesh(vtk_files: list[Path]) -> dict:
    """OpenCourant anim_to_vtk frames (legacy unstructured grids)."""
    frames, fields, indices = [], {}, None
    for f in sorted(vtk_files):
        r = vtk.vtkUnstructuredGridReader()
        r.SetFileName(str(f))
        r.ReadAllScalarsOn()
        r.Update()
        pts, polys, fdata = _arrays(_surface(_structural(r.GetOutput())))
        if indices is None:
            indices = polys
        elif len(polys) != len(indices):
            continue  # topology changed (erosion): keep the frames we can morph
        frames.append({"label": re.sub(r".*A(\d{3})\.vtk$", r"\1", f.name), "positions": pts})
        for name, vals in fdata.items():
            meta = _field_meta(name)
            if meta:
                fields.setdefault(meta, []).append(vals)
    return _pack("mm", indices, frames, fields)


def aero_mesh(vtk_dir: Path, velocity: float, skip=("lowerWall",)) -> dict:
    """foamToVTK patch output (.vtp per patch); pressure turned into Cp = p / (0.5 U^2)."""
    parts = [p for p in vtk_dir.rglob("*.vtp") if not any(s in p.name for s in skip)]
    append = vtk.vtkAppendPolyData()
    for p in parts:
        r = vtk.vtkXMLPolyDataReader()
        r.SetFileName(str(p))
        r.Update()
        append.AddInputData(r.GetOutput())
    append.Update()
    pts, polys, fdata = _arrays(_surface(append.GetOutput()))
    fields = {}
    if "p" in fdata:
        fields[("Cp", "diverging", "")] = [fdata["p"] / (0.5 * velocity**2)]
    if "pMean" in fdata:
        fields[("Cp (time-averaged)", "diverging", "")] = [fdata["pMean"] / (0.5 * velocity**2)]
    return _pack("m", polys, [{"label": "final", "positions": pts}], fields)


def _last_boundary(vtk_dir: Path) -> list[Path]:
    """The patch files (.vtp) of the last write time of a foamToVTK output."""
    def time_of(d: Path) -> float:
        m = re.search(r"_(\d+(?:\.\d+)?)$", d.name)
        return float(m.group(1)) if m else -1.0
    dirs = [d for d in vtk_dir.iterdir() if d.is_dir() and (d / "boundary").is_dir()] if vtk_dir.is_dir() else []
    return sorted((max(dirs, key=time_of) / "boundary").glob("*.vtp")) if dirs else []


def surface_field(vtk_dir: Path, velocity: float, groups: list[tuple[str, str]],
                  average_iterations: int = 0) -> dict[str, np.ndarray]:
    """The full-resolution surface pressure of a steady CFD run, one row per boundary face, for
    field surrogates: center, normal, area, Cp = p / (0.5 U^2), group (index into `groups`, a list
    of (name, patch-name regex), first match wins; unmatched patches are left out) and patch.
    Cp comes from the time-averaged pressure (pMean, the run's last `average_iterations`) when
    every patch has it, else from the last iteration's p; `time_averaged` / `average_iterations`
    say which, so the two kinds are not mixed in training."""
    cols: dict[str, list] = {k: [] for k in ("center", "normal", "area", "cp", "group", "patch")}
    patches: list[str] = []
    files = _last_boundary(vtk_dir)
    mean = bool(files) and all(_has_cell_array(f, "pMean") for f in files)
    for f in files:
        name = f.stem.split("%")[0]
        g = next((i for i, (_, rx) in enumerate(groups) if re.fullmatch(rx, name)), None)
        if g is None:
            continue
        rd = vtk.vtkXMLPolyDataReader()
        rd.SetFileName(str(f))
        rd.Update()
        poly = rd.GetOutput()
        p = poly.GetCellData().GetArray("pMean" if mean else "p")
        if poly.GetNumberOfCells() == 0 or p is None:
            continue
        normals = vtk.vtkPolyDataNormals()
        normals.SetInputData(poly)
        normals.ComputeCellNormalsOn()
        normals.ComputePointNormalsOff()
        normals.SplittingOff()
        normals.ConsistencyOff()
        normals.AutoOrientNormalsOff()
        normals.Update()
        sizes = vtk.vtkCellSizeFilter()
        sizes.SetInputData(poly)
        sizes.ComputeAreaOn()
        sizes.ComputeVolumeOff()
        sizes.ComputeLengthOff()
        sizes.ComputeVertexCountOff()
        sizes.Update()
        centers = vtk.vtkCellCenters()
        centers.SetInputData(poly)
        centers.Update()
        n = poly.GetNumberOfCells()
        cols["center"].append(vtk_to_numpy(centers.GetOutput().GetPoints().GetData()))
        cols["normal"].append(vtk_to_numpy(normals.GetOutput().GetCellData().GetNormals()))
        cols["area"].append(vtk_to_numpy(sizes.GetOutput().GetCellData().GetArray("Area")))
        cols["cp"].append(vtk_to_numpy(p) / (0.5 * velocity**2))
        cols["group"].append(np.full(n, g, np.uint8))
        cols["patch"].append(np.full(n, len(patches), np.uint16))
        patches.append(name)
    if not patches:
        return {}
    out = {k: np.concatenate(v) for k, v in cols.items()}
    for k in ("center", "normal", "area", "cp"):
        out[k] = out[k].astype(np.float32)
    out["patches"] = np.array(patches)
    out["groups"] = np.array([n for n, _ in groups])
    out["velocity"] = np.float32(velocity)
    out["time_averaged"] = np.bool_(mean)
    out["average_iterations"] = np.int32(average_iterations if mean else 0)
    return out


def field_averaged(path: Path) -> bool:
    """Whether a field.npz holds a time-averaged Cp (False for the last iteration's, as before 0.6.1)."""
    with np.load(path) as f:
        return bool(f["time_averaged"]) if "time_averaged" in f.files else False


def _has_cell_array(path: Path, name: str) -> bool:
    rd = vtk.vtkXMLPolyDataReader()
    rd.SetFileName(str(path))
    rd.UpdateInformation()
    return any(rd.GetCellArrayName(i) == name for i in range(rd.GetNumberOfCellArrays()))


def boundary_surface(vtk_dir: Path, skip: tuple[str, ...] = ("lowerWall",)) -> tuple[np.ndarray, np.ndarray, dict]:
    """Triangulated boundary patches of the last write time: (points, triangle indices, point
    fields); patches whose name contains one of `skip` are left out."""
    append = vtk.vtkAppendPolyData()
    n = 0
    for f in _last_boundary(vtk_dir):
        if any(k in f.stem for k in skip):
            continue
        r = vtk.vtkXMLPolyDataReader()
        r.SetFileName(str(f))
        r.Update()
        append.AddInputData(r.GetOutput())
        n += 1
    if not n:
        return np.zeros((0, 3), np.float32), np.zeros(0, np.uint32), {}
    append.Update()
    return _arrays(_surface(append.GetOutput()))


def pack_surface(points: np.ndarray, indices: np.ndarray, fields: list[tuple[str, str, np.ndarray]],
                 same_range: tuple[str, ...] = ()) -> dict:
    """A triangle mesh for the viewer from per-point fields [(name, kind, values)]; the fields in
    `same_range` share one colour range (e.g. computed and predicted Cp side by side). Without
    triangles (no result files to show) the mesh is empty."""
    if len(indices) == 0:
        return _pack("m", None, [], {})
    mesh = _pack("m", np.asarray(indices, np.uint32), [{"label": "final", "positions": points}],
                 {(name, kind, ""): [np.asarray(v, np.float32)] for name, kind, v in fields})
    shared = [mesh["fields"][n]["range"] for n in same_range if n in mesh["fields"]]
    if shared:
        lo, hi = min(r[0] for r in shared), max(r[1] for r in shared)
        for n in same_range:
            if n in mesh["fields"]:
                mesh["fields"][n]["range"] = [lo, hi]
    return mesh


def _pack(units: str, indices, frames, fields) -> dict:
    if indices is None or not frames:
        return {"units": units, "indices": "", "frames": [], "fields": {}}
    out_fields = {}
    used = np.unique(indices)  # ignore points not on any triangle (e.g. the impactor node)
    for (name, kind, unit), vals in fields.items():
        stacked = np.concatenate([v[used] for v in vals])
        if kind == "diverging":
            # symmetric about 0 so the grey midpoint means "zero"; clip rare spikes
            m = float(np.percentile(np.abs(stacked), 99.5))
            lo, hi = -m, m
        elif len(stacked) > 1000:
            # robust range: a few extreme points would wash out the colour scale
            lo, hi = (float(x) for x in np.percentile(stacked, [1, 99]))
        else:
            lo, hi = float(stacked.min()), float(stacked.max())
        out_fields[name] = {"kind": kind, "unit": unit, "range": [lo, hi],
                            "frames": [_b64(v, "<f4") for v in vals]}
    return {
        "units": units,
        "indices": _b64(indices, "<u4"),
        "frames": [{"label": f["label"], "positions": _b64(f["positions"], "<f4")}
                   if f.get("positions") is not None else {"label": f["label"]} for f in frames],
        "fields": out_fields,
    }


# --- transient CFD frames (OpenFOAM `surfaces` function object, one .vtp per write time) ----

def _read_vtp(path: Path) -> vtk.vtkPolyData:
    r = vtk.vtkXMLPolyDataReader()
    r.SetFileName(str(path))
    r.Update()
    tri = vtk.vtkTriangleFilter()
    tri.SetInputData(r.GetOutput())
    tri.Update()
    return tri.GetOutput()


def _point_arrays(poly: vtk.vtkPolyData) -> dict[str, np.ndarray]:
    pd = poly.GetPointData()
    return {pd.GetArray(i).GetName(): vtk_to_numpy(pd.GetArray(i))
            for i in range(pd.GetNumberOfArrays()) if pd.GetArray(i) is not None}


def _decimated(poly: vtk.vtkPolyData, target_tris: int) -> tuple[vtk.vtkPolyData, np.ndarray]:
    """Decimate a static surface once; returns it plus, per kept point, the source point id."""
    n = poly.GetNumberOfPolys()
    if n <= target_tris:
        return poly, np.arange(poly.GetNumberOfPoints())
    dec = vtk.vtkDecimatePro()  # keeps a subset of the input points (no new ones)
    dec.SetInputData(poly)
    dec.SetTargetReduction(1 - target_tris / n)
    dec.PreserveTopologyOn()
    dec.Update()
    out = dec.GetOutput()
    # map kept points back to source ids (exact positions) so per-frame values can be picked
    src = vtk_to_numpy(poly.GetPoints().GetData())
    index = {tuple(p): i for i, p in enumerate(src)}
    pts = vtk_to_numpy(out.GetPoints().GetData())
    ids = np.array([index[tuple(p)] for p in pts], dtype=np.int64)
    return out, ids


def _frame_time(path: Path) -> str:
    return path.parent.name  # .../<time>/<surface>.vtp


def surface_animation(vtp_files: list[Path], velocity: float, target_tris: int | None = None,
                      max_frames: int = 100, camera: str | None = None) -> dict:
    """Animate one static surface (plane or body): geometry once, Cp and |U| per frame.

    Frames are thinned to `max_frames` and the surface decimated to `target_tris` so the JSON
    stays in the tens of MB for a browser."""
    files = sorted(vtp_files, key=lambda f: float(_frame_time(f)))
    if len(files) > max_frames:
        step = -(-len(files) // max_frames)
        files = files[::step]
    if not files:
        return _pack("m", None, [], {})
    first = _read_vtp(files[0])
    geom, ids = _decimated(first, target_tris) if target_tris else (first, None)
    pts = vtk_to_numpy(geom.GetPoints().GetData()).astype(np.float32)
    polys = vtk_to_numpy(geom.GetPolys().GetConnectivityArray()).astype(np.uint32)
    q = 0.5 * velocity**2
    fields: dict[tuple[str, str, str], list[np.ndarray]] = {}
    frames = []
    for i, f in enumerate(files):
        arrays = _point_arrays(first if i == 0 else _read_vtp(f))
        sel = (lambda a: a[ids]) if ids is not None else (lambda a: a)
        # velocity first: it shows the flow; Cp is mostly near zero away from the body
        if "U" in arrays:
            fields.setdefault(("Velocity", "sequential", "m/s"), []).append(
                np.linalg.norm(sel(arrays["U"]), axis=1).astype(np.float32))
        if "p" in arrays:
            fields.setdefault(("Cp", "diverging", ""), []).append(sel(arrays["p"]) / q)
        frames.append({"label": f"t = {float(_frame_time(f)):g} s", "positions": pts if i == 0 else None})
    out = _pack("m", polys, frames, fields)
    if camera:
        out["camera"] = camera  # viewer hint: "side" looks along -y at the x-z plane
    return out


def _clean_decimate(poly, target_tris: int, with_speed: bool = True):
    """Merge duplicate points and quadric-decimate, carrying |U| along as 'Umag'.

    Iso-surfaces from sampling are full of duplicate points and slivers."""
    from vtk.util.numpy_support import numpy_to_vtk

    arrays = _point_arrays(poly)
    if with_speed and "U" in arrays:
        mag = numpy_to_vtk(np.linalg.norm(arrays["U"], axis=1).astype(np.float32), deep=True)
        mag.SetName("Umag")
        poly.GetPointData().AddArray(mag)
    clean = vtk.vtkCleanPolyData()
    clean.SetInputData(poly)
    clean.Update()
    poly = clean.GetOutput()
    if poly.GetNumberOfPolys() > target_tris:
        q = vtk.vtkQuadricDecimation()
        q.SetInputData(poly)
        q.SetTargetReduction(1 - target_tris / poly.GetNumberOfPolys())
        q.AttributeErrorMetricOn()
        q.Update()
        poly = q.GetOutput()
    pts = vtk_to_numpy(poly.GetPoints().GetData()).astype(np.float32) if poly.GetPoints() else np.zeros((0, 3), np.float32)
    polys = vtk_to_numpy(poly.GetPolys().GetConnectivityArray()).astype(np.uint32)
    umag = poly.GetPointData().GetArray("Umag")
    speed = vtk_to_numpy(umag).astype(np.float32) if umag is not None else None
    return pts, polys, speed


def isosurface_snapshot(vtp_file: Path, target_tris: int = 60_000) -> dict:
    """A single vortex iso-surface (topology changes every frame, so no animation)."""
    pts, polys, speed = _clean_decimate(_read_vtp(vtp_file), target_tris)
    fields = {("Velocity", "sequential", "m/s"): [speed]} if speed is not None else {}
    return _pack("m", polys, [{"label": f"t = {float(_frame_time(vtp_file)):g} s", "positions": pts}], fields)


def isosurface_animation(vtp_files: list[Path], context_vtp: Path | None = None,
                         target_tris: int = 20_000, max_frames: int = 60) -> dict:
    """Animate an iso-surface whose topology changes every frame (e.g. a free surface):
    every frame carries its own positions and indices; `context` is static grey geometry."""
    files = sorted(vtp_files, key=lambda f: float(_frame_time(f)))
    if len(files) > max_frames:
        step = -(-len(files) // max_frames)
        files = files[::step] + ([files[-1]] if (len(files) - 1) % step else [])
    frames, speeds = [], []
    for f in files:
        pts, polys, speed = _clean_decimate(_read_vtp(f), target_tris)
        if not len(polys):
            continue
        frames.append({"label": f"t = {float(_frame_time(f)):g} s",
                       "positions": _b64(pts, "<f4"), "indices": _b64(polys, "<u4")})
        speeds.append(speed if speed is not None else np.zeros(len(pts), np.float32))
    out = {"units": "m", "indices": "", "frames": frames, "fields": {}}
    if speeds:
        stacked = np.concatenate(speeds)
        lo, hi = (float(x) for x in np.percentile(stacked, [1, 99]))
        out["fields"]["Velocity"] = {"kind": "sequential", "unit": "m/s", "range": [lo, hi],
                                     "frames": [_b64(v, "<f4") for v in speeds]}
    if context_vtp is not None and context_vtp.exists():
        pts, polys, _ = _clean_decimate(_read_vtp(context_vtp), 60_000, with_speed=False)
        out["context"] = {"positions": _b64(pts, "<f4"), "indices": _b64(polys, "<u4")}
    return out
