#!/bin/bash
# Run a self-contained SU2 case written by simkivo-model (an Allrun in the case directory, which
# calls SU2_CFD or shape_optimization.py with NP ranks).
#   run_case.sh [NPROCS]
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"
export NP=${1:-${SIMKIVO_NPROCS:-1}}
[ -f Allrun ] || { echo "[su2] no Allrun in $(pwd)" >&2; exit 2; }
command -v SU2_CFD >/dev/null || { echo "[su2] SU2_CFD not found in $SU2_HOME (run install.sh)" >&2; exit 2; }
bash ./Allrun
echo "[su2] case finished"
