#!/bin/bash
# Install the OpenCourant release under $SIMKIVO_SOLVERS/dist for this machine's CPU architecture.
# Run on the cluster login node (compute nodes often have no internet access):
#   SIMKIVO_SOLVERS=/apps/simkivo-solvers ./install.sh      (simkivo deploy-solvers --opencourant)
# The download is checked against the sha256 GitHub publishes for the release asset.
set -eo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
root=${SIMKIVO_SOLVERS:-$(dirname "$here")}
tag=latest-20261011
dest="$root/dist/opencourant-${tag#latest-}"

case "$(uname -m)" in
  aarch64|arm64) asset=OpenCourant_linuxa64.zip
                 sha=ded9814e2460767353d591c89695ba1f76251291041943ab0ad73070a6c865f7 ;;
  x86_64)        asset=OpenCourant_linux64.zip
                 sha=6cb419677ca36d73acb96218cc0cf5e4f7d50494d9c7812ba27935e3c0f8ec94 ;;
  *) echo "[opencourant] unsupported architecture $(uname -m)" >&2; exit 2 ;;
esac

if [ -d "$dest/OpenCourant/exec" ]; then
  echo "[opencourant] already installed: $dest/OpenCourant"
  exit 0
fi
mkdir -p "$dest"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/$asset" "https://github.com/OpenCourant/OpenCourant/releases/download/$tag/$asset"
echo "$sha  $tmp/$asset" | sha256sum -c - >/dev/null \
  || { echo "[opencourant] sha256 mismatch for $asset" >&2; exit 3; }
if command -v unzip >/dev/null; then
  unzip -q "$tmp/$asset" -d "$dest"
else
  python3 -m zipfile -e "$tmp/$asset" "$dest"
fi
chmod +x "$dest"/OpenCourant/exec/* 2>/dev/null || true
echo "[opencourant] installed $asset ($tag) in $dest/OpenCourant"
