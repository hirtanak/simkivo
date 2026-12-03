# Source in a job: . "$SIMKIVO_SOLVERS/opencourant/env.sh"  (or set OPENCOURANT_HOME first)
# OpenCourant = community continuation of OpenRadioss (AGPL-3.0), https://github.com/OpenCourant/OpenCourant
: "${OPENCOURANT_HOME:=${SIMKIVO_SOLVERS:-/opt/solvers}/dist/opencourant-20261011/OpenCourant}"
case "$(uname -m)" in
  aarch64|arm64) OC_ARCH=linuxa64 ;;
  *)             OC_ARCH=linux64 ;;
esac
export OPENCOURANT_HOME OC_ARCH
export RAD_CFG_PATH="$OPENCOURANT_HOME/hm_cfg_files"
export RAD_H3D_PATH="$OPENCOURANT_HOME/extlib/h3d/lib/$OC_ARCH"
export LD_LIBRARY_PATH="$OPENCOURANT_HOME/extlib/hm_reader/$OC_ARCH:$RAD_H3D_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export OMP_STACKSIZE=400m
export PATH="$OPENCOURANT_HOME/exec:$PATH"
ulimit -s unlimited 2>/dev/null || true
