# simkivo-model

[日本語](README.ja.md)

Turns product parameters (JSON) into case directories a solver can run: CAD (CadQuery) → mesh (Gmsh or snappyHexMesh) → solver input → KPI extraction.

| Product | CAD | Mesh | Solver | KPIs |
|---|---|---|---|---|
| `crashbox` square tube with beads (crush triggers) | Mid-surface loft in CadQuery | Quad shells with Gmsh (100 % quads without beads) or, optionally, MeshNavo | OpenCourant: rigid wall + moving wall (mass, initial velocity) + self-contact TYPE7, units g-mm-ms | Absorbed energy, crush, peak and mean force, CFE |
| `ahmed` Ahmed body | CadQuery, variable slant angle | snappyHexMesh on the cluster | OpenFOAM simpleFoam, k-ω SST, moving ground | Cd, Cl (mean and spread of the last 50 iterations) |
| `motorbike-screen` windscreen on the tutorial motorBike | CadQuery screen (length, rake, width) replacing the tutorial's | snappyHexMesh | simpleFoam, forces per part (screen, rider, helmet) | Cd, Cl, part Cd |
| `motorbike-les` transient motorBike | Tutorial geometry | snappyHexMesh, 806k cells | pimpleFoam DDES, adaptive time step | Mean and RMS Cd, Cl, dominant lift frequency, Strouhal number |
| `motorbike-splash` water dumped on the motorBike | Tutorial geometry | Dynamic interface refinement | interFoam (VOF) | Peak downward load, time of peak, impulse |
| `bench-beam` cantilever with an end load (LLM bench) | Block, plane stress | blockMesh, 20 cells through the depth | solidDisplacementFoam, stops on the residual; parallel on real clusters (at least 1000 cells per rank), 1 rank in the dev containers; reactions from equilibrium | Tip deflection, reaction, root moment |
| `bench-channel` laminar flow between parallel plates (LLM bench) | 2D channel | blockMesh | simpleFoam (laminar) | Pressure drop between two sections, flow balance |
| `bench-cylinder` 2D laminar flow past a cylinder (LLM bench, DFG 2D-1) | Channel with a cylinder | Gmsh, boundary-layer quads, extruded one cell, gmshToFoam | simpleFoam (laminar), parabolic inlet | Cd, Cl (chosen reference velocity and length), force per depth, front-rear pressure difference |

```bash
simkivo-model schema crashbox                 # JSON Schema of the parameters (UI forms, LLM tools)
simkivo-model crashbox -o runs/cb --params '{"thickness": 2.0, "beads": [{"z": 170}]}'
simkivo-model ahmed -o runs/a35 --params '{"slant_angle": 35}' --iterations 400
simkivo-model motorbike-screen -o runs/s1 --params '{"length": 0.2, "rake_deg": 40}'
```

Each command writes the case and prints JSON with the solver command to run on the cluster. Reference results and how to reproduce every sample are in [docs/SAMPLES.md](../../docs/SAMPLES.md).

## MeshNavo as the mesher of the crash box

`simkivo-model crashbox --mesher meshnavo` (option `mesher: meshnavo` of the product) meshes with [MeshNavo](https://github.com/hirtanak/MeshNavo) 0.5 instead of Gmsh, the default. Install it with `uv sync --group meshnavo` or `simkivo-model[meshnavo]`; without a wheel for your machine (x86_64, for example) this builds it from source and needs Rust.

- **Geometry**: one connected STEP shell of flat faces without holes, bounded by straight edges. Curved faces or edges, holes, separate shells and gaps are refused with an error.
- **Element size**: every face is split in the same number of halving steps, so neighbouring faces share their nodes. `--size` picks the number of steps whose mean element edge is closest to it. More than 500,000 triangles before recombination (about 250,000 quads) are refused.
- **Element shape**: elements keep the proportions of their face. Gmsh keeps its elements close to the asked size instead. With beads, the narrow bead faces get much shorter edges than the rest. Shorter edges mean a smaller time step of the explicit solver, so a run with MeshNavo can take much longer (22 times in the beaded case below). For beaded tubes Gmsh is the better choice.

Default tube (60 × 60 × 200 mm) and the same with one bead at z = 170 mm; elements; shortest / mean / longest edge in mm:

| | Element size 5 | 10 | 15 |
|---|---|---|---|
| Plain, Gmsh | 1920; 5.0 / 5.0 / 5.0 | 480; 10.0 / 10.0 / 10.0 | 224; 14.2 / 14.6 / 15.2 |
| Plain, MeshNavo | 4096; 1.9 / 4.1 / 6.3 | 1024; 3.8 / 8.1 / 12.5 | 256; 7.5 / 16.3 / 25.0 |
| One bead, Gmsh | 1980; 3.3 / 5.0 / 6.1 | 567; 3.6 / 9.5 / 12.3 | 271; 3.6 / 14.1 / 16.6 |
| One bead, MeshNavo | 4156; 0.5 / 3.4 / 10.3 | 1052; 0.9 / 6.8 / 20.5 | 268; 1.8 / 13.7 / 41.0 |

OpenCourant results at element size 5 (Gmsh / MeshNavo; 50 kg at 10 m/s, 20 ms, 4 cores, 2026-12-31):

| | Crush (mm) | Peak force (kN) | Mean force (kN) | Absorbed energy (J) | Engine time |
|---|---|---|---|---|---|
| Plain | 24.00 / 26.52 (+10.5 %) | 212.4 / 212.8 (+0.2 %) | 102.7 / 93.5 (−9.0 %) | 2466 / 2480 (+0.6 %) | 11.1 s / 33.0 s |
| One bead | 32.20 / 35.38 (+9.9 %) | 123.6 / 113.9 (−7.8 %) | 76.4 / 69.6 (−8.9 %) | 2462 / 2463 (+0.1 %) | 17.4 s / 380.2 s |

All four runs ended normally, but the results of the two meshers are not interchangeable: do not mix them in one study. No mesh convergence study was made, so this does not tell which is closer to the converged value. The absorbed energy says little here, because nearly all of the 2500 J of impact energy is absorbed in every case. Treat MeshNavo as experimental.

Note: OpenFOAM tutorial `controlDict` files may define function objects inline. Edits to separate files such as `system/forceCoeffs` are then ignored. Simkivo edits `functions/<name>` in `controlDict` with `foamDictionary` and checks that the change was applied.
