#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-only
# Adapted for Simkivo from the OpenFOAM tutorial multiphase/interFoam/RAS/motorBike
# (GPL-3.0, OpenCFD Ltd. and the OpenFOAM authors). Modified by Hiroshi Tanaka, December 2026.
# Water dumped on the motorBike: interFoam (VOF) with interface-adaptive refinement, based on
# tutorials/multiphase/interFoam/RAS/motorBike. Writes free-surface frames for animation and
# the force history on the bike/rider.
#
#   run_motorbike_splash.sh [NPROCS]
# Env (defaults = tutorial): SPLASH_END_TIME=2  SPLASH_FRAME_DT=0.02
#   SPLASH_BOX="(0 -0.5 1.5) (2 0.5 1.75)"  (water block, m)   SPLASH_MAX_REFINEMENT=4
#   SPLASH_MAX_CELLS=2000000  SPLASH_MAX_CO=0.5
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"
[ -f ./case.env ] && . ./case.env
if ls log.* >/dev/null 2>&1; then
  echo "[splash] this directory already contains log.* files; run in a fresh directory" >&2
  exit 3
fi
. "$WM_PROJECT_DIR/bin/tools/RunFunctions"

np=${1:-${SIMKIVO_NPROCS:-1}}
END_TIME=${SPLASH_END_TIME:-2}
FRAME_DT=${SPLASH_FRAME_DT:-0.02}
BOX=${SPLASH_BOX:-"(0 -0.5 1.5) (2 0.5 1.75)"}
MAX_REF=${SPLASH_MAX_REFINEMENT:-4}
MAX_CELLS=${SPLASH_MAX_CELLS:-2000000}
MAX_CO=${SPLASH_MAX_CO:-0.5}
T="$FOAM_TUTORIALS/multiphase/interFoam/RAS/motorBike"

cp -r "$T/0.orig" "$T/constant" "$T/system" .
mkdir -p constant/triSurface
cp -f "$FOAM_TUTORIALS/resources/geometry/motorBike.obj.gz" constant/triSurface/

# The tutorial decomposes 5 ways in x (hierarchical 5 1 1). Keep that for np=5; otherwise slab
# the domain along x too, which suits a sheet of water falling over the bike.
foamDictionary -entry numberOfSubdomains -set "$np" system/decomposeParDict >/dev/null
foamDictionary -entry method -set hierarchical system/decomposeParDict >/dev/null
foamDictionary -entry coeffs/n -set "($np 1 1)" system/decomposeParDict >/dev/null 2>&1 \
  || foamDictionary -entry hierarchicalCoeffs/n -set "($np 1 1)" system/decomposeParDict >/dev/null
cd_=system/controlDict
foamDictionary -entry endTime -set "$END_TIME" "$cd_" >/dev/null
foamDictionary -entry writeInterval -set 0.25 "$cd_" >/dev/null   # checkpoints
foamDictionary -entry purgeWrite -set 2 "$cd_" >/dev/null
foamDictionary -entry maxCo -set "$MAX_CO" "$cd_" >/dev/null
foamDictionary -entry maxAlphaCo -set "$MAX_CO" "$cd_" >/dev/null
dm=constant/dynamicMeshDict
foamDictionary -entry dynamicRefineFvMeshCoeffs/maxRefinement -set "$MAX_REF" "$dm" >/dev/null
foamDictionary -entry dynamicRefineFvMeshCoeffs/maxCells -set "$MAX_CELLS" "$dm" >/dev/null
# the water block lives in a list entry foamDictionary cannot address: replace the line
sed -i -E "s|^( *box ).*;|\\1$BOX;|" system/setFieldsDict
grep -q "box *$BOX" system/setFieldsDict || { echo "[splash] water box not applied" >&2; exit 4; }

# outputs: free surface every frame, bike surface once, forces on bike and rider
foamDictionary -entry functions/freeSurface -set "{
  type surfaces; libs (sampling); writeControl adjustableRunTime; writeInterval $FRAME_DT;
  surfaceFormat vtk; formatOptions { vtk { format binary; } }; interpolationScheme cellPoint;
  fields (U);
  surfaces { water { type isoSurface; isoField alpha.water; isoValue 0.5; interpolate true; } }
}" "$cd_" >/dev/null 2>&1
foamDictionary -entry functions/bodySurface -set "{
  type surfaces; libs (sampling); writeControl adjustableRunTime; writeInterval $END_TIME;
  surfaceFormat vtk; formatOptions { vtk { format binary; } };
  fields (); surfaces { body { type patch; patches (\"motorBike.*\"); } }
}" "$cd_" >/dev/null 2>&1
for part in "total:motorBike.*" "rider:motorBike_rider-.*"; do
  name=${part%%:*}; patches=${part#*:}
  foamDictionary -entry "functions/forces_$name" -set "{
    type forces; libs (forces); writeControl timeStep; writeInterval 1; log no;
    patches (\"$patches\"); rho rho; CofR (0.72 0 0);
  }" "$cd_" >/dev/null 2>&1
done
foamDictionary -entry functions/freeSurface/type -value "$cd_" | grep -q surfaces \
  || { echo "[splash] output functions not applied" >&2; exit 4; }

echo "[splash] np=$np end=$END_TIME s box=$BOX maxRefinement=$MAX_REF maxCells=$MAX_CELLS"
runApplication surfaceFeatureExtract
runApplication blockMesh
runApplication decomposePar -force
runParallel snappyHexMesh -overwrite
ls -d processor* | xargs -I {} rm -f ./{}/constant/polyMesh/refinementHistory
restore0Dir -processor
runParallel setFields
runParallel interFoam
if grep -l "FOAM FATAL" log.* 2>/dev/null; then echo "[splash] FATAL in the logs above" >&2; exit 1; fi

grep -a '^Time = ' log.interFoam | tail -1
echo "[splash] steps: $(grep -ac '^Time = ' log.interFoam)  frames: $(ls -d postProcessing/freeSurface/*/ 2>/dev/null | wc -l)"
