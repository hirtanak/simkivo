#!/bin/sh
# Download OpenCourant QA crash models (pinned commit) into solvers/samples/opencourant/<case>/.
# Models: (C) SISW Siemens Industry Software Inc., CC BY-NC 4.0 (non-commercial use only).
set -e
COMMIT=cb760c206e346eff12161a2268b134ef9d48a4ef   # release latest-20261011
BASE="https://raw.githubusercontent.com/OpenCourant/OpenCourant/$COMMIT/qa-tests/miniqa/CRASH"
OUT="$(cd "$(dirname "$0")/.." && pwd)/samples/opencourant"

fetch_case() {  # name  subpath  root
  name=$1; sub=$2; root=$3
  d="$OUT/$name"; mkdir -p "$d/reference"
  for f in "${root}_0000.rad" "${root}_0001.rad" qadiags.inc readme.txt; do
    curl -fsSL "$BASE/$sub/data/$f" -o "$d/$f"
  done
  for f in "${root}_0000.out" "${root}_0001.out"; do
    curl -fsSL "$BASE/$sub/reference/$f" -o "$d/reference/$f"
  done
  echo "$COMMIT" > "$d/SOURCE_COMMIT"
  echo "fetched $name -> $d"
}

fetch_case tritubv4 crashtriangles TRITUBV4      # triangular-shell tube crush
fetch_case box1bl   crashsection/box1_42 BOX1BL  # box section crush
