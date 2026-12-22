#!/bin/bash
# Install SU2 (LGPL-2.1) with its Python tools, numpy, scipy and Open MPI under
# $SIMKIVO_SOLVERS/dist for this machine's CPU architecture, from conda-forge with micromamba.
# No root needed. Run on the cluster login node (compute nodes often have no internet access):
#   SIMKIVO_SOLVERS=/apps/simkivo-solvers ./install.sh      (simkivo deploy-solvers --su2)
# micromamba is checked against the sha256 GitHub publishes for the release asset.
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=${SIMKIVO_SOLVERS:-$(dirname "$here")}
mamba_tag=2.10.0-0
su2=8.5.0
dest="$root/dist/su2-$su2"

case "$(uname -m)" in
  aarch64|arm64) asset=micromamba-linux-aarch64
                 sha=5a4b89f59e08f077d2110b791b803ee0984478e2768fe3274d9300ee6bff603d ;;
  x86_64)        asset=micromamba-linux-64
                 sha=443d1d661dae658b6759b11202ab3f914678e4a0fff571d27c0d574182d1b520 ;;
  *) echo "[su2] unsupported architecture $(uname -m)" >&2; exit 2 ;;
esac

if [ -x "$dest/bin/SU2_CFD_AD" ] && "$dest/bin/python" -c "import numpy, scipy" 2>/dev/null; then
  echo "[su2] already installed: $dest"
  exit 0
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/micromamba" "https://github.com/mamba-org/micromamba-releases/releases/download/$mamba_tag/$asset"
echo "$sha  $tmp/micromamba" | sha256sum -c - >/dev/null \
  || { echo "[su2] sha256 mismatch for $asset" >&2; exit 3; }
chmod +x "$tmp/micromamba"
rm -rf "$dest"
MAMBA_ROOT_PREFIX="$tmp/root" "$tmp/micromamba" create -y -q -p "$dest" -c conda-forge \
  --override-channels "su2=$su2" "python=3.11" "numpy>=2" "scipy>=1.14"
for tool in SU2_CFD SU2_CFD_AD SU2_DEF SU2_DOT_AD SU2_GEO shape_optimization.py; do
  [ -e "$dest/bin/$tool" ] || { echo "[su2] $tool missing after install" >&2; exit 4; }
done
echo "[su2] installed SU2 $su2 in $dest"
