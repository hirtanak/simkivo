#!/bin/bash
# Install CalculiX (ccx, GPL-2.0-or-later) with Python, numpy and scipy under $SIMKIVO_SOLVERS/dist
# for this machine's CPU architecture, from conda-forge with micromamba. No root needed.
# Run on the cluster login node (compute nodes often have no internet access):
#   SIMKIVO_SOLVERS=/apps/simkivo-solvers ./install.sh      (simkivo deploy-solvers --calculix)
# micromamba is checked against the sha256 GitHub publishes for the release asset.
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=${SIMKIVO_SOLVERS:-$(dirname "$here")}
mamba_tag=2.10.0-0
ccx=2.24
dest="$root/dist/calculix-$ccx"

case "$(uname -m)" in
  aarch64|arm64) asset=micromamba-linux-aarch64
                 sha=5a4b89f59e08f077d2110b791b803ee0984478e2768fe3274d9300ee6bff603d ;;
  x86_64)        asset=micromamba-linux-64
                 sha=443d1d661dae658b6759b11202ab3f914678e4a0fff571d27c0d574182d1b520 ;;
  *) echo "[calculix] unsupported architecture $(uname -m)" >&2; exit 2 ;;
esac

if [ -x "$dest/bin/ccx" ] && "$dest/bin/python" -c "import numpy, scipy" 2>/dev/null; then
  echo "[calculix] already installed: $dest"
  exit 0
fi
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/micromamba" "https://github.com/mamba-org/micromamba-releases/releases/download/$mamba_tag/$asset"
echo "$sha  $tmp/micromamba" | sha256sum -c - >/dev/null \
  || { echo "[calculix] sha256 mismatch for $asset" >&2; exit 3; }
chmod +x "$tmp/micromamba"
rm -rf "$dest"
MAMBA_ROOT_PREFIX="$tmp/root" "$tmp/micromamba" create -y -q -p "$dest" -c conda-forge \
  --override-channels "calculix=$ccx" "python=3.12" "numpy>=2" "scipy>=1.14"
"$dest/bin/python" -c "import numpy, scipy" \
  || { echo "[calculix] numpy/scipy missing after install" >&2; exit 4; }
echo "[calculix] installed CalculiX $ccx with Python $("$dest/bin/python" -c 'import sys; print(sys.version.split()[0])') in $dest"
