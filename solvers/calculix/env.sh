# Source in a job: . "$SIMKIVO_SOLVERS/calculix/env.sh"  (or set CALCULIX_HOME first)
# CalculiX (GPL-2.0-or-later, http://www.calculix.de) from conda-forge, installed by install.sh
: "${CALCULIX_HOME:=${SIMKIVO_SOLVERS:-/opt/solvers}/dist/calculix-2.24}"
export CALCULIX_HOME
export PATH="$CALCULIX_HOME/bin:$PATH"
export OMP_NUM_THREADS=${OMP_NUM_THREADS:-${SIMKIVO_NPROCS:-1}}
