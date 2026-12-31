# SPDX-License-Identifier: GPL-3.0-only
# Source in a job: . "$SIMKIVO_SOLVERS/openfoam/env.sh"
: "${OPENFOAM_ROOT:=/usr/lib/openfoam/openfoam2606}"
# OpenFOAM's bashrc trips over `set -u` / `set -e`; relax them while sourcing.
_of_opts=$-
set +eu
. "$OPENFOAM_ROOT/etc/bashrc"
case $_of_opts in *e*) set -e ;; esac
unset _of_opts
# Extra mpirun flags. Unset = --oversubscribe (small dev containers report fewer slots than
# ranks); real clusters set SIMKIVO_MPIRUN_FLAGS="" (or e.g. "--bind-to core") in clusters.yaml.
export FOAM_MPIRUN_FLAGS="${FOAM_MPIRUN_FLAGS-${SIMKIVO_MPIRUN_FLAGS---oversubscribe}}"
