#!/usr/bin/env python3
"""Check the built packages before a release: license metadata, license files and dependencies.

    uv build --all-packages -o dist && python3 scripts/check_dist.py dist

Only simkivo-gmsh may be GPL and need Gmsh, and it is not released: with --release it must be
absent (docs/compliance/licensing-0.9.0.md).
"""

import re
import sys
import tarfile
import zipfile
from email import message_from_string
from pathlib import Path

DUAL = ("MIT OR Apache-2.0", {"LICENSE-MIT", "LICENSE-APACHE"})
EXPECTED = {
    "simkivo-api": DUAL, "simkivo-bench": DUAL, "simkivo-cloud": DUAL, "simkivo-llm": DUAL, "simkivo-scheduler": DUAL,
    "simkivo-model": ("(MIT OR Apache-2.0) AND MIT", DUAL[1] | {"LICENSES/MeshNavo-MIT.txt"}),
    "simkivo-gmsh": ("GPL-3.0-only", {"LICENSE"}),
}


def read(path: Path) -> dict[str, str]:
    """File name (below the package's own directory) -> text, of metadata and license files."""
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as z:
            files = {n.split(".dist-info/", 1)[1].removeprefix("licenses/"): z.read(n)
                     for n in z.namelist() if ".dist-info/" in n}
    else:
        with tarfile.open(path) as t:
            files = {m.name.split("/", 1)[1]: t.extractfile(m).read()
                     for m in t.getmembers() if m.isfile() and re.search(r"/(PKG-INFO|LICENSE[^/]*|LICENSES/.*)$", m.name)}
    return {n: b.decode() for n, b in files.items()}


def problems(path: Path) -> list[str]:
    files = read(path)
    meta = message_from_string(files["METADATA" if path.suffix == ".whl" else "PKG-INFO"])
    name, version = meta["Name"], meta["Version"]
    license_, wanted = EXPECTED[name]
    out = []
    if meta["License-Expression"] != license_:
        out.append(f"license is {meta['License-Expression']}, not {license_}")
    if set(meta.get_all("License-File") or []) != wanted:
        out.append(f"license files are {meta.get_all('License-File')}, not {sorted(wanted)}")
    for f in wanted:
        text = files.get(f, "")
        if not text.strip():
            out.append(f"{f} is missing")
        elif ("GNU GENERAL PUBLIC LICENSE" in text) != (name == "simkivo-gmsh"):
            out.append(f"{f} is not the text of {license_}")
    requires = meta.get_all("Requires-Dist") or []
    if any(re.match(r"(simkivo-)?gmsh\b", r) for r in requires) != (name == "simkivo-gmsh"):
        out.append("only simkivo-gmsh may require Gmsh, and it must")
    minor = ".".join(version.split(".")[:2])
    for r in requires:
        if r.startswith("simkivo-") and f">={minor}." not in r:
            out.append(f"{r}: does not ask for the packages of {minor}")
    return out


def main(dist: Path, release: bool = False) -> int:
    paths = sorted([*dist.glob("*.whl"), *dist.glob("*.tar.gz")])
    kinds = {(re.match(r"[a-z_]+(?=-)", p.name)[0].replace("_", "-"), p.suffix) for p in paths}
    wanted = {(n, s) for n in EXPECTED for s in (".whl", ".gz") if not (release and n == "simkivo-gmsh")}
    failed = [f"missing: {n} ({s})" for n, s in sorted(wanted - kinds)]
    failed += [f"must not be here: {n} ({s})" for n, s in sorted(kinds - wanted)]
    failed += [f"{p.name}: {x}" for p in paths for x in problems(p)]
    print("\n".join(failed) or f"{len(paths)} packages ok")
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), "--release" in sys.argv[2:]))
