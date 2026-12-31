#!/bin/bash
# Install the built wheels into new environments, away from the workspace, and build a crash box:
# as released (MeshNavo from the extra simkivo-model[meshnavo]; needs Rust where it has no wheel), with
# no mesher at all, and with Gmsh. With --release DIST has no simkivo-gmsh and the last one is left out.
#   scripts/check_wheel_install.sh DIST [--release]
set -euo pipefail
dist=$(cd "$1" && pwd)
check=$(cd "$(dirname "$0")" && pwd)/check_no_gmsh.py
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
# the dependency versions of uv.lock
uv export -q --locked --all-packages --all-groups --no-emit-workspace --no-hashes -o "$tmp/constraints.txt"
cd "$tmp"
model=$(ls "$dist"/simkivo_model-*.whl)
mapfile -t others < <(ls "$dist"/*.whl | grep -v -e simkivo_gmsh -e simkivo_model-)

# the command of docs/SETUP.md, "From the wheels"
uv venv -q --python 3.12 released
uv pip install -q --python released/bin/python -c constraints.txt "simkivo-model[meshnavo] @ file://$model" "${others[@]}"
python3 "$check" released/bin/python
released/bin/python -c 'import simkivo_api.main'
released/bin/simkivo-model crashbox -o released-case --size 10 > /dev/null
if released/bin/simkivo-model bench-cylinder -o cylinder 2> message; then echo "bench-cylinder ran without Gmsh" >&2; exit 1; fi
grep -q simkivo-gmsh message
echo "as released: ok"

# without the extra: everything but the crash box, which says what is missing
uv venv -q --python 3.12 bare
uv pip install -q --python bare/bin/python -c constraints.txt "$model" "${others[@]}"
python3 "$check" bare/bin/python
bare/bin/python -c 'import simkivo_api.main'
bare/bin/simkivo-model bench-channel -o bare-channel > /dev/null
if bare/bin/simkivo-model crashbox -o bare-case 2> message; then echo "a crash box without a mesher" >&2; exit 1; fi
grep -q 'simkivo-model\[meshnavo\]' message
echo "without a mesher: ok"

[ "${2:-}" = --release ] && exit 0
uv venv -q --python 3.12 full
uv pip install -q --python full/bin/python -c constraints.txt "$dist"/*.whl
if python3 "$check" full/bin/python; then echo "check_no_gmsh.py misses Gmsh" >&2; exit 1; fi
full/bin/simkivo-model crashbox -o full-case --size 10 --mesher gmsh > /dev/null
echo "with Gmsh: ok"
