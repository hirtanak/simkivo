#!/bin/bash
# Install the built wheels into new environments, away from the workspace, and build a crash box:
# with Gmsh (default) and without it (MeshNavo; needs Rust where MeshNavo has no wheel).
#   scripts/check_wheel_install.sh DIST
set -euo pipefail
dist=$(cd "$1" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# the dependency versions of uv.lock
uv export -q --locked --all-packages --all-groups --no-emit-workspace --no-hashes -o "$tmp/constraints.txt"
cd "$tmp"
has_gmsh='import importlib.util as u; print(all(map(u.find_spec, ("gmsh", "simkivo_gmsh"))))'

uv venv -q --python 3.12 full
uv pip install -q --python full/bin/python -c constraints.txt "$dist"/*.whl
[ "$(full/bin/python -c "$has_gmsh")" = True ]
full/bin/simkivo-model crashbox -o full-case --size 10 > /dev/null
echo "with Gmsh: ok"

uv venv -q --python 3.12 free
wheels=$(ls "$dist"/*.whl | grep -v simkivo_gmsh)
uv pip install -q --python free/bin/python -c constraints.txt $wheels meshnavo
[ "$(free/bin/python -c "$has_gmsh")" = False ]
free/bin/python -c 'import simkivo_api.main'
free/bin/simkivo-model crashbox -o free-case --size 10 --mesher meshnavo > /dev/null
if free/bin/simkivo-model bench-cylinder -o cylinder 2> message; then echo "bench-cylinder ran without Gmsh" >&2; exit 1; fi
grep -q simkivo-gmsh message
echo "without Gmsh: ok"
