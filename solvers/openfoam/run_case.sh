#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-only
# Run a self-contained OpenFOAM case written by simkivo-model (an Allrun in the case directory).
#   run_case.sh [NPROCS]
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"
# OpenFOAM RunFunctions skip steps whose log exists -> stale results would be reported.
if ls log.* >/dev/null 2>&1; then
  echo "[openfoam] this directory already contains log.* files; run in a fresh directory" >&2
  exit 3
fi
. "$WM_PROJECT_DIR/bin/tools/RunFunctions"
export NP=${1:-${SIMKIVO_NPROCS:-1}}
[ -f Allrun ] || { echo "[openfoam] no Allrun in $(pwd)" >&2; exit 2; }
. ./Allrun
if grep -l "FOAM FATAL" log.* 2>/dev/null; then
  echo "[openfoam] FATAL error in the logs above" >&2
  exit 1
fi
echo "[openfoam] case finished"
