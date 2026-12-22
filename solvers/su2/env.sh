# Source in a job: . "$SIMKIVO_SOLVERS/su2/env.sh"  (or set SU2_HOME first)
# SU2 (LGPL-2.1, https://su2code.github.io) from conda-forge, installed by install.sh; its own
# Open MPI (5.x) runs the ranks of one job
: "${SU2_HOME:=${SIMKIVO_SOLVERS:-/opt/solvers}/dist/su2-8.5.0}"
export SU2_HOME SU2_RUN="$SU2_HOME/bin"
export PATH="$SU2_HOME/bin:$PATH"
export PYTHONPATH="$SU2_HOME/bin${PYTHONPATH:+:$PYTHONPATH}"
export OMP_NUM_THREADS=1
