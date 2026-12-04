#!/bin/bash
# Run an OpenCourant (OpenRadioss-format) model: starter, then engine under MPI.
#   run.sh MODEL_0000.rad [NPROCS]
# NPROCS defaults to $SIMKIVO_NPROCS (set by simkivo job scripts), else 1.
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"

starter_deck=${1:?usage: run.sh MODEL_0000.rad [NPROCS]}
np=${2:-${SIMKIVO_NPROCS:-1}}
engine_deck=${starter_deck/_0000.rad/_0001.rad}
[ -f "$engine_deck" ] || { echo "engine deck $engine_deck not found" >&2; exit 2; }

echo "[opencourant] starter: $starter_deck np=$np"
"starter_${OC_ARCH}_gf" -i "$starter_deck" -np "$np" -nt 1

echo "[opencourant] engine: $engine_deck np=$np"
if [ "$np" -gt 1 ]; then
  # unset SIMKIVO_MPIRUN_FLAGS = --oversubscribe (small dev containers report fewer slots than ranks)
  # absolute path and the environment passed on: ranks started over ssh on other nodes (an MPI
  # without scheduler support, e.g. HPC-X under PBS) get neither PATH nor env.sh's variables
  mpirun ${SIMKIVO_MPIRUN_FLAGS---oversubscribe} -x LD_LIBRARY_PATH -x RAD_CFG_PATH -x RAD_H3D_PATH \
    -x OMP_STACKSIZE -np "$np" "$OPENCOURANT_HOME/exec/engine_${OC_ARCH}_gf_ompi" -i "$engine_deck" -nt 1
else
  "engine_${OC_ARCH}_gf" -i "$engine_deck" -nt 1
fi

# Post-process: animation frames -> VTK, time history -> CSV. Releases name the converters
# with or without a _gf suffix (20261011: anim_to_vtk_linux64_gf).
tool() { command -v "$1_gf" >/dev/null 2>&1 && echo "$1_gf" || echo "$1"; }
anim_to_vtk=$(tool "anim_to_vtk_${OC_ARCH}")
th_to_csv=$(tool "th_to_csv_${OC_ARCH}")
base=${starter_deck%_0000.rad}
for f in "$base"A[0-9][0-9][0-9] "$base"A[0-9][0-9][0-9].gz; do
  [ -f "$f" ] || continue
  a=${f%.gz}
  [ "$f" = "$a" ] || gunzip -kf "$f"   # /ANIM/GZIP output
  "$anim_to_vtk" "$a" > "$a.vtk"
done
for t in "${starter_deck%_0000.rad}"T[0-9][0-9]; do
  [ -f "$t" ] && "$th_to_csv" "$t" >/dev/null
done
grep -E "NORMAL TERMINATION|ERROR TERMINATION" "${engine_deck%.rad}.out" || true
grep -q "NORMAL TERMINATION" "${engine_deck%.rad}.out"
