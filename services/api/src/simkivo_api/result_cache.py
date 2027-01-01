"""Results of earlier runs reused for identical cases (LLM bench replay, LLM_BENCH_LARGE §11.7).

Off unless SIMKIVO_RESULT_CACHE names a directory. A case is identical when the product, the
cluster, the resolved parameters and options, the code that builds and reads the case (all of
simkivo_model and the product catalogue, and simkivo_gmsh for the cases meshed with Gmsh) and the
version of the mesher the case uses (Gmsh, MeshNavo or neither) are the same; the built files themselves are not hashed (CAD files carry a timestamp).
The number of ranks and the solver on the cluster are not part of the key: results differ by round-off between
rank counts, and an updated solver needs a new cache directory. Both are why the cache is for replaying a bench,
not for production studies. The build info of the computed run is kept with its result (`Entry.build_info`).
On a hit the run is neither built nor submitted: the cached result files are copied into the run and it ends in the cached state, with the KPIs
of the original run, its core-hours (`_usage`, so effort counts stay those of the real
computation) and `_reused_from` = the original run. On a miss the run is computed as usual and its
result is stored when it ends (COMPLETED or FAILED; cancelled and errored runs are not stored).
"""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from simkivo_model.meshers import mesher_versions

STORED_STATES = ("COMPLETED", "FAILED")


@functools.cache
def code_fingerprint(mesher: str | None = None) -> str:
    """Hash of the code that writes a case with this mesher and reads its results: any change
    gives new keys."""
    import simkivo_model

    from . import products

    h = hashlib.sha256()
    gmsh = find_spec("simkivo_gmsh") if mesher == "gmsh" else None
    for package in (simkivo_model.__file__, gmsh and gmsh.origin):
        if package:
            root = Path(package).parent
            for f in sorted(root.rglob("*.py")):
                h.update(str(f.relative_to(root)).encode() + b"\0" + f.read_bytes())
    h.update(Path(products.__file__).read_bytes())
    return h.hexdigest()


def case_key(product: str, cluster: str, params: dict, options: dict,
             versions: dict[str, str | None] | None = None) -> str:
    """versions: the version of the case's mesher; default: the installed one."""
    mesher = _mesher(product, options)
    versions = versions or mesher_versions(mesher)
    text = json.dumps([product, cluster, params, options, code_fingerprint(mesher), versions], sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def _mesher(product: str, options: dict) -> str | None:
    from .products import PRODUCTS

    return PRODUCTS[product].mesher(options)


def _built_with(run: Any) -> dict[str, str | None] | None:
    """The version of the run's mesher recorded when it was built (records may name others too); None: not
    recorded, also where the record names the mesher without a version."""
    mesher = _mesher(run.product, run.options)
    version = ((run.build_info or {}).get("mesher_versions") or {}).get(mesher)
    return {mesher: version} if version else None


def _provenance(run: Any) -> dict[str, Any]:
    """The build info worth keeping with a result: not where its job ran."""
    return {k: v for k, v in (run.build_info or {}).items() if k not in ("cache_key", "array", "workdir")}


@dataclass
class Entry:
    key: str
    state: str
    kpis: dict[str, Any]
    error: str | None
    failure: str | None
    run_id: str
    results: Path
    mesher_versions: dict[str, str | None]  # empty: no mesher, or not recorded
    ntasks: int | None = None
    built: dict[str, Any] = dataclasses.field(default_factory=dict)  # build info of the run that was computed

    @property
    def build_info(self) -> dict[str, Any]:
        """For a run that gets this result: how the computed case was built (its platform, versions and case
        hash; no case was built now), and which run that was."""
        return {**self.built, "cache_key": self.key, "reused_from": self.run_id, "mesher_versions": self.mesher_versions,
                "reused": {"run_id": self.run_id, "ntasks": self.ntasks}}


class ResultCache:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(cls) -> ResultCache | None:
        path = os.environ.get("SIMKIVO_RESULT_CACHE", "").strip()
        return cls(Path(path)) if path else None

    def get(self, key: str) -> Entry | None:
        meta = self.root / key / "meta.json"
        if not meta.is_file():
            return None
        m = json.loads(meta.read_text())
        return Entry(key, m["state"], m["kpis"], m.get("error"), m.get("failure"), m["run_id"],
                     self.root / key / "results", m.get("mesher_versions") or {}, m.get("ntasks"),
                     m.get("build_info") or {})

    def put(self, key: str, run: Any, results: Path) -> None:
        """Store a finished run's result (first one wins: a key's result never changes)."""
        if run.state not in STORED_STATES or (self.root / key / "meta.json").exists():
            return
        tmp = Path(tempfile.mkdtemp(dir=self.root, prefix=".tmp-"))
        try:
            if results.is_dir():
                shutil.copytree(results, tmp / "results")
            (tmp / "meta.json").write_text(json.dumps({
                "state": run.state, "kpis": run.kpis or {}, "error": run.error, "failure": run.failure,
                "run_id": run.id, "product": run.product, "cluster": run.cluster,
                "params": run.params, "options": run.options, "ntasks": run.ntasks,
                "mesher_versions": _built_with(run) or {}, "build_info": _provenance(run),
            }, indent=1, default=str))
            try:
                tmp.rename(self.root / key)
            except OSError:  # stored meanwhile by another run of the same case
                shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def import_run(self, run: Any, results: Path, states: tuple[str, ...] = STORED_STATES,
                   assume_installed: bool = False) -> str | None:
        """Store a run made earlier (e.g. before the cache was on) under today's key, with its KPIs
        read again from its result files by today's product code. Its parameters and options are
        validated again, so fields added since get their defaults (which must reproduce what the
        code did before). Assumes the run's case is what today's code writes for them (the
        operator's judgement: do not import runs that failed because of a bug fixed since). The key
        gets the version of the mesher the run was built with. A meshed run from before versions were
        recorded is left out, because nothing tells which it was; assume_installed: the operator knows
        that it was the installed one."""
        from types import SimpleNamespace

        from .products import PRODUCTS

        if run.state not in states or not results.is_dir():
            return None
        product = PRODUCTS[run.product]
        params = product.params.model_validate(run.params).model_dump()
        options = product.options.model_validate(product.stored(run.options)).model_dump()
        versions, assumed = _built_with(run), False
        if versions is None and product.mesher(options):
            if not assume_installed:
                return None
            versions = mesher_versions(product.mesher(options))
            if not all(versions.values()):
                return None  # it is not installed: nothing to assume
            assumed = True
        key = case_key(run.product, run.cluster, params, options, versions)
        kpis = PRODUCTS[run.product].kpis(results, run.options, run.params)
        if (run.kpis or {}).get("_usage"):
            kpis["_usage"] = run.kpis["_usage"]
        self.put(key, SimpleNamespace(state=run.state, kpis=kpis, error=run.error, failure=run.failure,
                                      id=run.id, product=run.product, cluster=run.cluster,
                                      params=params, options=options, ntasks=run.ntasks,
                                      build_info={**(run.build_info or {}), "mesher_versions": versions,
                                                  **({"mesher_version_assumed": True} if assumed else {})}), results)
        return key

    def rekey(self, assume_installed: bool = False) -> list[tuple[str, str]]:
        """After a change of the model code every key changes: store each entry again under
        today's key (KPIs read again from its files). Returns (old, new) for the moved ones.
        assume_installed: see import_run."""
        from types import SimpleNamespace

        moved = []
        for d in sorted(p for p in self.root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            m = json.loads((d / "meta.json").read_text())
            run = SimpleNamespace(state=m["state"], kpis=m["kpis"], error=m.get("error"), failure=m.get("failure"),
                                  id=m["run_id"], product=m["product"], cluster=m["cluster"],
                                  params=m["params"], options=m["options"], ntasks=m.get("ntasks"),
                                  build_info={**(m.get("build_info") or {}), "mesher_versions": m.get("mesher_versions")})
            new = self.import_run(run, d / "results", assume_installed=assume_installed)
            if new and new != d.name:
                moved.append((d.name, new))
        return moved

    def apply(self, entry: Entry, results: Path) -> dict[str, Any]:
        """Copy the cached files into a run's results; the fields the run gets."""
        if entry.results.is_dir():
            shutil.copytree(entry.results, results, dirs_exist_ok=True)
        kpis = dict(entry.kpis)
        kpis["_reused_from"] = entry.run_id
        return {"state": entry.state, "kpis": kpis, "error": entry.error, "failure": entry.failure,
                "notice": f"result reused from run {entry.run_id} (identical case)"}
