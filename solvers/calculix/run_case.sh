#!/bin/bash
# Run a self-contained CalculiX case written by simkivo-model (an Allrun in the case directory,
# which may call ccx and the environment's python).
#   run_case.sh [NPROCS]
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"
export NP=${1:-${SIMKIVO_NPROCS:-1}}
[ -f Allrun ] || { echo "[calculix] no Allrun in $(pwd)" >&2; exit 2; }
command -v ccx >/dev/null || { echo "[calculix] ccx not found in $CALCULIX_HOME (run install.sh)" >&2; exit 2; }
bash ./Allrun
echo "[calculix] case finished"
