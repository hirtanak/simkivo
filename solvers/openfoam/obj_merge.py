#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Merge OBJ surfaces: drop named groups from a base OBJ and append other OBJ files.

    obj_merge.py BASE.obj[.gz] OUT.obj [--drop GROUP ...] [--add PART.obj ...]

Only `v`, `g` and `f` records are kept (normals/texture indices are stripped), which is all
snappyHexMesh needs. Vertices used only by dropped groups are kept; they are harmless.
"""

import argparse
import gzip
import sys


def read(path):
    opener = gzip.open if path.endswith(".gz") else open
    verts, faces, group = [], [], "default"
    with opener(path, "rt") as f:
        for line in f:
            if line.startswith("v "):
                verts.append(line.split()[1:4])
            elif line.startswith(("g ", "o ")):
                group = line.split(maxsplit=1)[1].strip()
            elif line.startswith("f "):
                ids = []
                for tok in line.split()[1:]:
                    i = int(tok.split("/")[0])
                    ids.append(i if i > 0 else len(verts) + 1 + i)  # negative = relative
                faces.append((group, ids))
    return verts, faces


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    ap.add_argument("--drop", nargs="*", default=[])
    ap.add_argument("--add", nargs="*", default=[])
    a = ap.parse_args(argv)

    verts, faces = read(a.base)
    groups = {g for g, _ in faces}
    missing = [g for g in a.drop if g not in groups]
    if missing:
        sys.exit(f"groups not found in {a.base}: {missing}")
    faces = [(g, ids) for g, ids in faces if g not in a.drop]
    for part in a.add:
        pv, pf = read(part)
        off = len(verts)
        verts += pv
        faces += [(g, [i + off for i in ids]) for g, ids in pf]

    with open(a.out, "w") as f:
        f.writelines("v " + " ".join(v) + "\n" for v in verts)
        current = None
        for g, ids in faces:
            if g != current:
                f.write(f"g {g}\n")
                current = g
            f.write("f " + " ".join(map(str, ids)) + "\n")
    print(f"[obj_merge] {len(verts)} vertices, {len(faces)} faces, "
          f"dropped {a.drop or '-'}, added {a.add or '-'}")


if __name__ == "__main__":
    main()
