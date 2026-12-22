# simkivo-model

[日本語](README.ja.md)

Turns product parameters (JSON) into case directories a solver can run: CAD (CadQuery) → mesh (Gmsh or snappyHexMesh) → solver input → KPI extraction.

| Product | CAD | Mesh | Solver | KPIs |
|---|---|---|---|---|
| `crashbox` square tube with beads (crush triggers) | Mid-surface loft in CadQuery | Quad shells with Gmsh (100 % quads without beads) | OpenCourant: rigid wall + moving wall (mass, initial velocity) + self-contact TYPE7, units g-mm-ms | Absorbed energy, crush, peak and mean force, CFE |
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

Note: OpenFOAM tutorial `controlDict` files may define function objects inline. Edits to separate files such as `system/forceCoeffs` are then ignored. Simkivo edits `functions/<name>` in `controlDict` with `foamDictionary` and checks that the change was applied.
