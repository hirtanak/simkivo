#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-only
# Adapted for Simkivo from the OpenFOAM tutorial incompressible/simpleFoam/motorBike
# (GPL-3.0, OpenCFD Ltd. and the OpenFOAM authors). Modified by Hiroshi Tanaka, December 2026.
# OpenFOAM motorBike tutorial (snappyHexMesh + simpleFoam) in the current directory.
#   run_motorbike.sh [NPROCS] [ITERATIONS]
# NPROCS defaults to $SIMKIVO_NPROCS; ITERATIONS defaults to 100 (tutorial: 500).
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"

np=${1:-${SIMKIVO_NPROCS:-1}}
iters=${2:-100}
# OpenFOAM RunFunctions skip steps whose log exists -> stale results would be reported.
if ls log.* >/dev/null 2>&1; then
  echo "[openfoam] this directory already contains log.* files; run in a fresh directory" >&2
  exit 3
fi

cp -r "$FOAM_TUTORIALS/incompressible/simpleFoam/motorBike/." .
# Allrun decomposes with system/decomposeParDict.6 (the name is fixed; the rank count is not).
dict=system/decomposeParDict.6
foamDictionary -entry numberOfSubdomains -set "$np" "$dict" >/dev/null
foamDictionary -entry method -set scotch "$dict" >/dev/null
foamDictionary -entry endTime -set "$iters" system/controlDict >/dev/null
foamDictionary -entry writeInterval -set "$iters" system/controlDict >/dev/null

echo "[openfoam] motorBike np=$np iterations=$iters ($(foamVersion 2>/dev/null || echo "$WM_PROJECT_VERSION"))"
./Allrun

# Allrun does not stop on errors: check the logs explicitly.
if grep -l "FOAM FATAL" log.* 2>/dev/null; then
  echo "[openfoam] FATAL error in the logs above" >&2
  exit 1
fi
grep -E "^Mesh stats|cells:" log.checkMesh* 2>/dev/null | head -3 || true

coeff=$(ls postProcessing/forceCoeffs*/0/coefficient.dat 2>/dev/null | head -1)
if [ -n "$coeff" ]; then
  # header line "# Time Cd Cs Cl ..." gives the column order
  awk '/^# Time/ {for (i = 2; i <= NF; i++) col[$i] = i - 1}
       !/^#/ {last = $0}
       END {split(last, v); printf "[openfoam] final iteration %s: Cd=%s Cl=%s\n", v[1], v[col["Cd"]], v[col["Cl"]]}' "$coeff"
fi
