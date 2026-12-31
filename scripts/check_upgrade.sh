#!/bin/bash
# Upgrade an installation from the wheels of an earlier release in place, and go back:
#   scripts/check_upgrade.sh OLD_DIST NEW_DIST
# The old packages make a database with a study of crash boxes, finished, failed and queued runs. Then the
# steps of docs/SETUP.md, "Update an installation from the wheels": backup, install over it, remove Gmsh.
# The new API has to start on that database, keep the results, refuse to go on with Gmsh cases silently, and
# keep old and new runs apart. At last the old packages and the backup are put back.
set -euo pipefail
old=$(cd "$1" && pwd) new=$(cd "$2" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
uv export -q --locked --all-packages --all-groups --no-emit-workspace --no-hashes -o "$tmp/constraints.txt"
cd "$tmp"
grep -v '^gmsh==' constraints.txt > old-constraints.txt
echo "gmsh==4.15.2" >> old-constraints.txt  # what 0.8.0 locked
export SIMKIVO_DATA=$tmp/data
wheels() { ls "$1"/*.whl | grep -v -e simkivo_gmsh; }
model() { ls "$1"/simkivo_model-*.whl; }

uv venv -q --python 3.12 env
mapfile -t before < <(wheels "$old")
uv pip install -q --python env/bin/python -c old-constraints.txt "${before[@]}"
env/bin/python "$here/check_upgrade.py" old "$tmp/data"
uv pip show -q --python env/bin/python gmsh  # it comes with 0.8.0

env/bin/simkivo-api backup --dir "$tmp/backup"
mapfile -t after < <(wheels "$new" | grep -v simkivo_model-)
uv pip install -q --python env/bin/python -c constraints.txt "simkivo-model[meshnavo] @ file://$(model "$new")" "${after[@]}"
if python3 "$here/check_no_gmsh.py" env/bin/python; then echo "expected Gmsh to be left over: update the docs" >&2; exit 1; fi
uv pip uninstall -q --python env/bin/python gmsh
python3 "$here/check_no_gmsh.py" env/bin/python
env/bin/simkivo-api db upgrade
env/bin/python "$here/check_upgrade.py" new "$tmp/data"
echo "upgrade: ok"

rm -f "$tmp"/data/simkivo.db*
cp "$tmp"/backup/*.db "$tmp/data/simkivo.db"
uv pip uninstall -q --python env/bin/python meshnavo
uv pip install -q --python env/bin/python -c old-constraints.txt "${before[@]}"
env/bin/python "$here/check_upgrade.py" back "$tmp/data"
echo "back to the old release: ok"
