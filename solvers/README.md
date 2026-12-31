# solvers

[日本語](README.ja.md)

Solver wrappers that the job scripts call on the clusters. Job scripts find them through `$SIMKIVO_SOLVERS` (the cluster's `solvers_root`, default `/opt/solvers`; the dev clusters mount this directory read-only there).

| Field | Solver | Version | License | Source |
|---|---|---|---|---|
| Crash (explicit) | **OpenCourant**, community continuation of OpenRadioss | `latest-20261011` (commit `cb760c2`) | AGPL-3.0 | GitHub Releases (`OpenCourant_linux64.zip` / `linuxa64.zip`), checked by SHA-256 |
| CFD | **OpenFOAM** (openfoam.com) | v2606 | GPL-3.0 | e.g. apt `openfoam2606-default` from dl.openfoam.com |
| CFD shape optimisation | **SU2** with `SU2_CFD_AD` (discrete adjoint), `SU2_DEF`, `SU2_DOT_AD`, `shape_optimization.py` and its own Open MPI 5 | 8.5.0 | LGPL-2.1 | conda-forge, installed with micromamba `2.10.0-0` (checked by SHA-256) by `su2/install.sh` |
| Structure (truss sizing) | **CalculiX** `ccx`, with Python 3.12, numpy and scipy for the optimiser of the `truss_sizing` product | 2.24 | GPL-2.0-or-later | conda-forge, installed with micromamba `2.10.0-0` (checked by SHA-256) by `calculix/install.sh` |

## OpenCourant

- The official OpenRadioss repository ended in September 2026. OpenCourant started in October 2026 as a community continuation. It contains the complete official history and keeps the same input format and tools (starter/engine, `anim_to_vtk`, `th_to_csv`).
- The release binaries are built on RHEL 8 / GCC 8.5. **The MPI engine crashes with Open MPI 4.1.6 (Ubuntu 24.04)**; the serial engine is fine. It works with Open MPI 4.1.2 (Ubuntu 22.04) and with the Open MPI 4.1.1 that Rocky Linux 9 ships (x86_64, TRITUBV4 on 8 ranks on one node and 16 ranks over two nodes). Use Open MPI 4.1.x on real clusters as well.

## Deploying to a cluster

```bash
simkivo deploy-solvers CLUSTER                 # copy openfoam/ and opencourant/ to solvers_root
simkivo deploy-solvers CLUSTER --opencourant   # also download and unpack OpenCourant on the cluster
simkivo deploy-solvers CLUSTER --calculix      # also install CalculiX + Python (conda-forge, ~400 MB, no root)
simkivo deploy-solvers CLUSTER --su2           # also install SU2 + Open MPI (conda-forge, ~700 MB, no root)
simkivo check CLUSTER                          # connection, scheduler, queue, workdir, solvers, MPI
```

- `opencourant/install.sh` downloads the official release for the CPU architecture (x86_64 or aarch64) and checks the SHA-256 that GitHub publishes. Run it on the login node: compute nodes often have no Internet access.
- `calculix/install.sh` puts a self-contained conda environment in `$SIMKIVO_SOLVERS/dist/calculix-2.24` (ccx, python, numpy, scipy). Kubernetes jobs reach it through the shared volume, so the solver image needs nothing extra.
- `SIMKIVO_MPIRUN_FLAGS`: unset means `--oversubscribe` (for the small dev containers). Set it to `""` on real clusters (`env` in `clusters.yaml`).
- `OPENFOAM_ROOT`: OpenFOAM installation (default `/usr/lib/openfoam/openfoam2606`).

## Local dev clusters: OpenCourant and samples

```bash
# OpenCourant for the containers (solvers/dist/ is not in Git); use OpenCourant_linux64.zip on x86_64 hosts
mkdir -p solvers/dist/opencourant-20261011 && cd $_ && \
  curl -LO https://github.com/OpenCourant/OpenCourant/releases/download/latest-20261011/OpenCourant_linuxa64.zip && \
  echo "ded9814e2460767353d591c89695ba1f76251291041943ab0ad73070a6c865f7  OpenCourant_linuxa64.zip" | shasum -a 256 -c && \
  unzip -q OpenCourant_linuxa64.zip
solvers/opencourant/fetch_samples.sh             # QA crash models TRITUBV4, BOX1BL (CC BY-NC 4.0)

simkivo submit dev-slurm --name tritubv4 --ntasks 4 --inputs solvers/samples/opencourant/tritubv4 --wait -- \
  '$SIMKIVO_SOLVERS/opencourant/run.sh TRITUBV4_0000.rad'
simkivo submit dev-pbs --name motorbike --ntasks 4 --wait -- \
  '$SIMKIVO_SOLVERS/openfoam/run_motorbike.sh "$SIMKIVO_NPROCS" 100'
```

For x86_64 the SHA-256 of `OpenCourant_linux64.zip` is `6cb419677ca36d73acb96218cc0cf5e4f7d50494d9c7812ba27935e3c0f8ec94`.

`opencourant/run.sh` runs starter → engine (MPI) → `anim_to_vtk` → `th_to_csv`.

## Scripts

| Script | Purpose | Size (reference) |
|---|---|---|
| `openfoam/run_case.sh` | Runs a self-contained case written by simkivo-model (its own `Allrun`, sourced with OpenFOAM's RunFunctions; `NP` = ranks). Used by the LLM-bench products | seconds to about 2 min |
| `openfoam/run_external_aero.sh` + `obj_merge.py` | Steady external aero (simpleFoam). Either a given body (Ahmed) or the tutorial motorBike with parts replaced (`AERO_BASE=motorbike-tutorial`); forces per part (`AERO_PART_FORCES`) and refinement per part (`AERO_REGION_LEVELS`) | about 360k cells, 3 to 5 min on 4 ranks |
| `openfoam/run_motorbike_les.sh` | 10 s DDES based on `pisoFoam/LES/motorBike` (pimpleFoam, adaptive time step, restartable from checkpoints every 0.5 s); planes, body and vortex surfaces for animation; time averaging from 2 s | 806k cells, 6.5 h on 8 ranks, about 1 GB of output; submit with a 24 h walltime |
| `openfoam/run_motorbike_splash.sh` | Water dumped on the motorBike, based on `interFoam/RAS/motorBike` (VOF, dynamic refinement at the interface); water surface every 0.02 s, forces on the bike and the rider | 30k to 75k cells, 24 min on 5 ranks for 2 s. **Keep the x-slab (hierarchical) decomposition**: a different decomposition on 8 ranks diverged at t = 0.41 s |
| `openfoam/run_motorbike.sh` | Plain motorBike tutorial (smoke test) | 355k cells, about 1 min |

Note: OpenFOAM tutorial `controlDict` files may define function objects inline, so editing a separate file such as `system/forceCoeffs` has no effect. Change `functions/<name>/...` in `controlDict` with `foamDictionary` and check that it was applied.

## Sample model license

`samples/opencourant/*` (downloaded, not in Git) is © Siemens Industry Software Inc., **CC BY-NC 4.0 (non-commercial use only)**.

## License of the wrappers

`openfoam/` is GPL-3.0-only ([LICENSE](openfoam/LICENSE)): `openfoam/les/` and the motorBike scripts are adapted from OpenFOAM's tutorials. The other wrappers are MIT OR Apache-2.0, like the rest of Simkivo.
