#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-only
# Adapted for Simkivo from the OpenFOAM tutorial incompressible/pisoFoam/LES/motorBike
# (GPL-3.0, OpenCFD Ltd. and the OpenFOAM authors). Modified by Hiroshi Tanaka, December 2026.
# motorBike transient DDES (long run) based on tutorials/incompressible/pisoFoam/LES/motorBike.
#   1) snappyHexMesh + simpleFoam (initial field)  2) pimpleFoam DDES with adaptive time step
#
#   run_motorbike_les.sh [NPROCS]
# Env (defaults): LES_END_TIME=10  LES_MAX_CO=1  LES_FRAME_DT=0.05  LES_AVG_START=2
#   LES_CHECKPOINT_DT=0.5  LES_STEADY_ITERS=300  LES_SURFACE_LEVELS="(6 7)"  LES_BOX_LEVEL=4
#   LES_Q_ISO=1000
# Restartable: running it again in the same directory continues from the last checkpoint.
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$here/env.sh"
[ -f ./case.env ] && . ./case.env
. "$WM_PROJECT_DIR/bin/tools/RunFunctions"

np=${1:-${SIMKIVO_NPROCS:-1}}
END_TIME=${LES_END_TIME:-10}
MAX_CO=${LES_MAX_CO:-1}
FRAME_DT=${LES_FRAME_DT:-0.05}
AVG_START=${LES_AVG_START:-2}
CHECKPOINT_DT=${LES_CHECKPOINT_DT:-0.5}
STEADY_ITERS=${LES_STEADY_ITERS:-300}
SURFACE_LEVELS=${LES_SURFACE_LEVELS:-"(6 7)"}
BOX_LEVEL=${LES_BOX_LEVEL:-4}
Q_ISO=${LES_Q_ISO:-1000}
BODY_DT=$(awk -v f="$FRAME_DT" 'BEGIN {print f * 5}')     # body pressure every 5th frame
VORTEX_DT=$(awk -v f="$FRAME_DT" 'BEGIN {print f * 10}')  # vortex surfaces every 10th frame
T="$FOAM_TUTORIALS/incompressible/pisoFoam/LES/motorBike"
mpi() { mpirun ${FOAM_MPIRUN_FLAGS} -np "$np" "$@" -parallel; }

render() {  # template -> file with @KEY@ substituted
  sed -e "s/@END_TIME@/$END_TIME/" -e "s/@MAX_CO@/$MAX_CO/" -e "s/@FRAME_DT@/$FRAME_DT/g" \
      -e "s/@AVG_START@/$AVG_START/" -e "s/@CHECKPOINT_DT@/$CHECKPOINT_DT/" -e "s/@Q_ISO@/$Q_ISO/" \
      -e "s/@BODY_DT@/$BODY_DT/" -e "s/@VORTEX_DT@/$VORTEX_DT/" \
      "$1" > "$2"
}

echo "[les] np=$np end=$END_TIME s maxCo=$MAX_CO frames every $FRAME_DT s, levels $SURFACE_LEVELS/$BOX_LEVEL"

# --- stage 1: mesh + steady initial field -------------------------------------------------
if [ ! -f .stage_mesh_done ]; then
  if ls log.* >/dev/null 2>&1; then
    echo "[les] logs from an unfinished first stage are present; use a fresh directory" >&2
    exit 3
  fi
  cp -r "$T/motorBike/." .
  cp -r "$T/lesFiles" ./lesFiles
  mkdir -p constant/triSurface
  cp -f "$FOAM_TUTORIALS/resources/geometry/motorBike.obj.gz" constant/triSurface/
  for d in system/decomposeParDict system/decomposeParDict.hierarchical system/decomposeParDict.ptscotch; do
    foamDictionary -entry numberOfSubdomains -set "$np" "$d" >/dev/null
  done
  foamDictionary -entry method -set scotch system/decomposeParDict >/dev/null
  foamDictionary -entry method -set scotch system/decomposeParDict.hierarchical >/dev/null
  sh=system/snappyHexMeshDict
  foamDictionary -entry castellatedMeshControls/refinementSurfaces/motorBike/level -set "$SURFACE_LEVELS" "$sh" >/dev/null
  foamDictionary -entry castellatedMeshControls/refinementRegions/refinementBox/levels -set "((1E15 $BOX_LEVEL))" "$sh" >/dev/null
  foamDictionary -entry endTime -set "$STEADY_ITERS" system/controlDict >/dev/null
  foamDictionary -entry writeInterval -set "$STEADY_ITERS" system/controlDict >/dev/null
  mkdir -p 0
  runApplication blockMesh
  runApplication decomposePar -decomposeParDict system/decomposeParDict.hierarchical
  runParallel snappyHexMesh -decomposeParDict system/decomposeParDict.ptscotch -overwrite
  find . -iname '*level*' -type f -delete
  restore0Dir -processor
  runParallel renumberMesh -overwrite
  runParallel potentialFoam -initialiseUBCs -writephi
  runParallel checkMesh -constant
  runParallel simpleFoam
  if grep -l "FOAM FATAL" log.* 2>/dev/null; then exit 1; fi
  touch .stage_mesh_done
fi

# --- stage 2: switch the case to DDES ---------------------------------------------------------
if [ ! -f .stage_les_ready ]; then
  cp -f lesFiles/fvSchemes system/
  cp -f "$here/les/fvSolution" system/
  cp -f lesFiles/turbulenceProperties constant/
  render "$here/les/controlDict.in" system/controlDict
  render "$here/les/simkivoOutputs.in" system/simkivoOutputs
  # keep the steady history apart: the LES restarts its clock at 0 and would append to it
  [ -d postProcessing ] && mv postProcessing postProcessing.steady
  for p in processor*; do
    last=$(ls -d "$p"/[0-9]* | grep -v '/0$' | sort -t/ -k2 -g | tail -1)
    rm -rf "$p/0"
    mv "$last" "$p/0"
    rm -rf "$p/0/uniform"
  done
  touch .stage_les_ready
fi

# --- stage 3: DDES (continues from the latest checkpoint) -----------------------------------
echo "[les] pimpleFoam start $(date -Is)" | tee -a log.pimpleFoam
mpi pimpleFoam >> log.pimpleFoam 2>&1
if grep -q "FOAM FATAL" log.pimpleFoam; then echo "[les] FATAL in log.pimpleFoam" >&2; exit 1; fi

grep -h "cells:" log.checkMesh | head -1
grep -E "^Time = " log.pimpleFoam | tail -1
echo "[les] steps: $(grep -c '^Time = ' log.pimpleFoam)  frames: $(ls -d postProcessing/framesPlanes/*/ 2>/dev/null | wc -l)"
