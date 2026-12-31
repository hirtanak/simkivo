#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-only
# Adapted for Simkivo from the OpenFOAM tutorial incompressible/simpleFoam/motorBike
# (GPL-3.0, OpenCFD Ltd. and the OpenFOAM authors). Modified by Hiroshi Tanaka, December 2026.
# External aerodynamics on a user body, using the motorBike tutorial as the template.
# Run in a case directory produced by simkivo_model.openfoam_case.write_case:
#   constant/triSurface/motorBike.obj   body surface [m], ground at z=0, flow +x
#   case.env                            AERO_* overrides
#   run_external_aero.sh [NPROCS]
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"
. ./case.env
# OpenFOAM RunFunctions skip steps whose log exists -> stale results would be reported.
if ls log.* >/dev/null 2>&1; then
  echo "[openfoam] this directory already contains log.* files; run in a fresh directory" >&2
  exit 3
fi
. "$WM_PROJECT_DIR/bin/tools/RunFunctions"

np=${1:-${SIMKIVO_NPROCS:-1}}
tut="$FOAM_TUTORIALS/incompressible/simpleFoam/motorBike"
cp -r "$tut/0.orig" "$tut/system" .
mkdir -p constant && cp -r "$tut/constant/." constant/   # keeps our triSurface/motorBike.obj
if [ "${AERO_BASE:-}" = motorbike-tutorial ]; then
  # body = the tutorial bike with groups replaced by our parts (AERO_DROP_GROUPS / AERO_ADD_PARTS)
  python3 "$here/obj_merge.py" "$FOAM_TUTORIALS/resources/geometry/motorBike.obj.gz" \
    constant/triSurface/motorBike.obj --drop ${AERO_DROP_GROUPS:-} \
    --add $(for f in ${AERO_ADD_PARTS:-}; do echo "constant/triSurface/$f"; done)
fi
[ -s constant/triSurface/motorBike.obj ] || { echo "missing body surface" >&2; exit 2; }
rm -f constant/triSurface/motorBike.obj.gz

dict=system/decomposeParDict.6
foamDictionary -entry numberOfSubdomains -set "$np" "$dict" >/dev/null
foamDictionary -entry method -set scotch "$dict" >/dev/null
foamDictionary -entry endTime -set "$AERO_ITERS" system/controlDict >/dev/null
foamDictionary -entry writeInterval -set "$AERO_ITERS" system/controlDict >/dev/null

# free stream (inlet and moving ground); turbulence scaled from the tutorial's 20 m/s values
k=$(awk -v u="$AERO_U" 'BEGIN {printf "%.6g", 0.24 * (u / 20) ^ 2}')
w=$(awk -v u="$AERO_U" 'BEGIN {printf "%.6g", 1.78 * (u / 20)}')
ic=0.orig/include/initialConditions
foamDictionary -entry flowVelocity -set "($AERO_U 0 0)" "$ic" >/dev/null
foamDictionary -entry turbulentKE -set "$k" "$ic" >/dev/null
foamDictionary -entry turbulentOmega -set "$w" "$ic" >/dev/null

# The tutorial controlDict defines its function objects inline (system/forceCoeffs is not read),
# so the reference values and the per-part coefficients are edited there.
cd_=system/controlDict
fo=functions/forceCoeffs1
foamDictionary -entry $fo/magUInf -set "$AERO_U" "$cd_" >/dev/null
foamDictionary -entry $fo/lRef -set "$AERO_LREF" "$cd_" >/dev/null
foamDictionary -entry $fo/Aref -set "$AERO_AREF" "$cd_" >/dev/null
foamDictionary -entry $fo/CofR -set "$AERO_COFR" "$cd_" >/dev/null
# per-part coefficients, same references: AERO_PART_FORCES="name:patchRegex ..."
for spec in ${AERO_PART_FORCES:-}; do
  name=${spec%%:*}; patches=${spec#*:}
  foamDictionary -entry "functions/forceCoeffs_$name" -set "{
    type forceCoeffs; libs (forces); writeControl timeStep; writeInterval 1; log no;
    patches (\"$patches\"); rho rhoInf; rhoInf 1; liftDir (0 0 1); dragDir (1 0 0);
    CofR $AERO_COFR; pitchAxis (0 1 0); magUInf $AERO_U; lRef $AERO_LREF; Aref $AERO_AREF; }" \
    "$cd_" >/dev/null 2>&1  # it echoes the dictionary; the check below catches failures
done
# time-averaged pressure over the last AERO_AVG_ITERS iterations (pMean, written with p): the
# steady solution keeps moving by a few percent between iterations, field surrogates learn the mean
if [ "${AERO_AVG_ITERS:-0}" -gt 0 ]; then
  start=$(( AERO_ITERS - AERO_AVG_ITERS + 1 )); [ "$start" -ge 1 ] || start=1
  foamDictionary -entry functions/fieldAverage_p -set "{
    type fieldAverage; libs (fieldFunctionObjects); timeStart $start; writeControl writeTime;
    restartOnRestart false; fields ( p { mean on; prime2Mean off; base iteration; } ); }" \
    "$cd_" >/dev/null 2>&1
  [ "$(foamDictionary -entry functions/fieldAverage_p/timeStart -value "$cd_")" = "$start" ] \
    || { echo "fieldAverage not applied" >&2; exit 4; }
fi
# fail loudly if the solver would still use other reference values
[ "$(foamDictionary -entry $fo/Aref -value "$cd_")" = "$AERO_AREF" ] || { echo "Aref not applied" >&2; exit 4; }

sh=system/snappyHexMeshDict
foamDictionary -entry geometry/refinementBox/min -set "$AERO_BOX_MIN" "$sh" >/dev/null
foamDictionary -entry geometry/refinementBox/max -set "$AERO_BOX_MAX" "$sh" >/dev/null
foamDictionary -entry castellatedMeshControls/refinementSurfaces/motorBike/level -set "$AERO_LEVELS" "$sh" >/dev/null
foamDictionary -entry castellatedMeshControls/refinementRegions/refinementBox/levels \
  -set "((1E15 ${AERO_BOX_LEVEL:-4}))" "$sh" >/dev/null
# finer levels for individual OBJ groups: AERO_REGION_LEVELS="group=min,max ..."
if [ -n "${AERO_REGION_LEVELS:-}" ]; then
  regions=$(for spec in $AERO_REGION_LEVELS; do lv=${spec#*=}; printf '%s { level (%s); } ' "${spec%%=*}" "${lv/,/ }"; done)
  foamDictionary -entry castellatedMeshControls/refinementSurfaces/motorBike/regions \
    -set "{ $regions}" "$sh" >/dev/null
fi

echo "[openfoam] external aero np=$np U=$AERO_U Aref=$AERO_AREF lRef=$AERO_LREF iters=$AERO_ITERS avg=${AERO_AVG_ITERS:-0}"
d="-decomposeParDict $dict"
runApplication surfaceFeatureExtract
runApplication blockMesh
runApplication $d decomposePar
runParallel $d snappyHexMesh -overwrite
runParallel $d topoSet
restore0Dir -processor
runParallel $d potentialFoam -writephi
runParallel $d checkMesh -writeFields '(nonOrthoAngle)' -constant
runParallel $d simpleFoam
runApplication reconstructParMesh -constant
runApplication reconstructPar -latestTime
# surface fields of the body for the dashboard
runApplication foamToVTK -latestTime -patches '(motorBikeGroup lowerWall)' -no-internal || true

if grep -l "FOAM FATAL" log.* 2>/dev/null; then
  echo "[openfoam] FATAL error in the logs above" >&2
  exit 1
fi
grep -h "cells:" log.checkMesh* | head -1
coeff=$(ls postProcessing/forceCoeffs*/0/coefficient.dat | head -1)
awk '/^# Time/ {for (i = 2; i <= NF; i++) col[$i] = i - 1}
     !/^#/ {last = $0}
     END {split(last, v); printf "[openfoam] final iteration %s: Cd=%s Cl=%s\n", v[1], v[col["Cd"]], v[col["Cl"]]}' "$coeff"
