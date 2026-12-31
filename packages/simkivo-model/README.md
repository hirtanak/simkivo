# simkivo-model

[日本語](README.ja.md)

Turns product parameters (JSON) into case directories a solver can run: CAD (CadQuery) → mesh (MeshNavo, snappyHexMesh or, on request, Gmsh) → solver input → KPI extraction.

| Product | CAD | Mesh | Solver | KPIs |
|---|---|---|---|---|
| `crashbox` square tube with beads (crush triggers) | Mid-surface loft in CadQuery | Quad shells with MeshNavo or, on request, Gmsh | OpenCourant: rigid wall + moving wall (mass, initial velocity) + self-contact TYPE7, units g-mm-ms | Absorbed energy, crush, peak and mean force, CFE |
| `ahmed` Ahmed body | CadQuery, variable slant angle | snappyHexMesh on the cluster | OpenFOAM simpleFoam, k-ω SST, moving ground | Cd, Cl (mean and spread of the last 50 iterations) |
| `motorbike-screen` windscreen on the tutorial motorBike | CadQuery screen (length, rake, width) replacing the tutorial's | snappyHexMesh | simpleFoam, forces per part (screen, rider, helmet) | Cd, Cl, part Cd |
| `motorbike-les` transient motorBike | Tutorial geometry | snappyHexMesh, 806k cells | pimpleFoam DDES, adaptive time step | Mean and RMS Cd, Cl, dominant lift frequency, Strouhal number |
| `motorbike-splash` water dumped on the motorBike | Tutorial geometry | Dynamic interface refinement | interFoam (VOF) | Peak downward load, time of peak, impulse |
| `bench-beam` cantilever with an end load (LLM bench) | Block, plane stress | blockMesh, 20 cells through the depth | solidDisplacementFoam, stops on the residual; parallel on real clusters (at least 1000 cells per rank), 1 rank in the dev containers; reactions from equilibrium | Tip deflection, reaction, root moment |
| `bench-channel` laminar flow between parallel plates (LLM bench) | 2D channel | blockMesh | simpleFoam (laminar) | Pressure drop between two sections, flow balance |
| `bench-cylinder` 2D laminar flow past a cylinder (LLM bench, DFG 2D-1) | Channel with a cylinder | Gmsh (on request), boundary-layer quads, extruded one cell, gmshToFoam | simpleFoam (laminar), parabolic inlet | Cd, Cl (chosen reference velocity and length), force per depth, front-rear pressure difference |

```bash
simkivo-model schema crashbox                 # JSON Schema of the parameters (UI forms, LLM tools)
simkivo-model crashbox -o runs/cb --params '{"thickness": 2.0, "beads": [{"z": 170}]}'
simkivo-model ahmed -o runs/a35 --params '{"slant_angle": 35}' --iterations 400
simkivo-model motorbike-screen -o runs/s1 --params '{"length": 0.2, "rake_deg": 40}'
```

Each command writes the case and prints JSON with the solver command to run on the cluster. Reference results and how to reproduce every sample are in [docs/SAMPLES.md](../../docs/SAMPLES.md).

## MeshNavo, the mesher of the crash box

`simkivo-model crashbox` meshes with [MeshNavo](https://github.com/hirtanak/MeshNavo) 0.5, installed by `uv sync` or `simkivo-model[meshnavo]`. Without a wheel for your machine (x86_64, for example) this builds it from source and needs Rust. `--mesher gmsh` (option `mesher: gmsh` of the product) uses Gmsh, the only mesher up to 0.8.0. It is in the GPL-3.0 package [simkivo-gmsh](../simkivo-gmsh), which you add on purpose: `uv sync --group gmsh`.

- **Geometry**: one connected STEP shell of flat faces without holes, bounded by straight edges. Curved faces or edges, holes, separate shells and gaps are refused with an error.
- **Element size**: `--size` is the mean element edge to come close to. When every face of the shell has four sides (convex), each edge gets the number of elements that fits its length; opposite edges of a face get the same number, so neighbouring faces share their nodes and the mesh is all quads. Simkivo makes this grid from blocks meshed by MeshNavo.
- **Other faces**: if one face is not like that, every face is split in the same number of halving steps, the number whose mean edge is closest to `--size`. Elements then keep the proportions of their face: narrow faces get very short edges, and the explicit solver a small time step.
- **Limit**: more than 500,000 triangles before recombination (about 250,000 quads) are refused.

Default tube (60 × 60 × 200 mm) and the same with one bead at z = 170 mm; elements; shortest / mean / longest edge in mm:

| | Element size 5 | 10 | 15 |
|---|---|---|---|
| Plain, Gmsh | 1920; 5.0 / 5.0 / 5.0 | 480; 10.0 / 10.0 / 10.0 | 224; 14.2 / 14.6 / 15.3 |
| Plain, MeshNavo | 1920; 5.0 / 5.0 / 5.0 | 480; 10.0 / 10.0 / 10.0 | 208; 15.0 / 15.2 / 15.4 |
| One bead, Gmsh | 1980; 3.3 / 5.0 / 6.1 | 565; 3.6 / 9.6 / 12.3 | 270; 3.6 / 14.1 / 16.6 |
| One bead, MeshNavo | 1920; 4.3 / 5.0 / 7.2 | 480; 6.0 / 10.0 / 12.0 | 240; 6.0 / 14.2 / 15.0 |

OpenCourant results at element size 5 (Gmsh / MeshNavo; 50 kg at 10 m/s, 20 ms, 4 cores, 2026-12-31):

| | Crush (mm) | Peak force (kN) | Mean force (kN) | Absorbed energy (J) | Engine time |
|---|---|---|---|---|---|
| Plain | 24.00 / 24.03 (+0.1 %) | 212.4 / 212.4 (0.0 %) | 102.7 / 102.6 (−0.1 %) | 2466 / 2466 (0.0 %) | 10.8 / 11.0 s |
| One bead | 32.20 / 33.40 (+3.7 %) | 123.6 / 133.0 (+7.7 %) | 76.4 / 73.6 (−3.7 %) | 2462 / 2459 (−0.1 %) | 17.8 / 14.3 s |

On the plain tube both meshers make the same 5 mm grid. The absorbed energy says little here, because nearly all of the 2500 J of impact energy is absorbed in every case. With the bead the results differ at 5 mm. With smaller elements they come together (one bead, same conditions):

| Element size | Crush (mm) | Peak force (kN) | Mean force (kN) | Engine time |
|---|---|---|---|---|
| 5 | 32.20 / 33.40 (+3.7 %) | 123.6 / 133.0 (+7.7 %) | 76.4 / 73.6 (−3.7 %) | 18 / 14 s |
| 4 | 35.61 / 34.88 (−2.0 %) | 119.3 / 119.1 (−0.2 %) | 69.3 / 70.6 (+1.9 %) | 35 / 29 s |
| 3 | 37.86 / 37.46 (−1.1 %) | 114.8 / 116.8 (+1.8 %) | 65.2 / 65.8 (+0.9 %) | 66 / 69 s |
| 2 | 39.41 / 39.34 (−0.2 %) | 110.5 / 110.5 (0.0 %) | 62.8 / 62.9 (+0.2 %) | 218 / 254 s |

The values themselves have not converged at 2 mm: from 3 to 2 mm the crush still grows by 4 to 5 %. With either mesher, the default 5 mm gives 15 to 18 % less crush and 17 to 22 % more mean force than 2 mm. Use 5 mm results to compare designs with care, not as absolute values, and do not mix the two meshers or element sizes in one study. No result was compared with a test.

**What it is good for.** Eighteen designs (no bead to three, on two or four walls, narrow, near the end) were solved with both meshers, and the comparison runs before every release: [qualification](../../docs/validation/0.9.0-release-qualification.md). At 5 mm, crush differs by up to 7 %, mean force by up to 8 % and peak force by up to 10.4 %, apart from the peak forces described next, and both choose nearly the same designs. Use MeshNavo at 5 mm to compare designs (screening), and check the finalists independently. With beads on all four walls the peak can come at the very end of the crush, when the last folds close; that value depends on the mesh, with either mesher (114 to 165 kN for one design), and smaller elements do not settle it. The KPI `late_force_ratio` tells: from 0.8 on, Simkivo marks the peak force as not reliable, in the run, studies, chat and MCP. Other loads and materials were not checked.

### Crash box KPIs

- `max_crush_mm` is the impactor's largest travel from its start position. It includes the initial gap (`load.gap_mm`, 0.5 mm by default), and so do `mean_force_kN` and the displacement of the curves. The meaning is the same as in earlier versions.
- `crush_stroke_mm` counts from the first contact and ends where the impactor first stops (`stop_time_ms`), so it leaves out the gap and any spring-back. Use it for an allowable stroke. The stop is interpolated between two output samples, so the stroke does not depend on the output interval; `max_crush_mm` stays the largest value at a sample. The contact is placed at the input gap when the impulses agree with it; otherwise the stroke is too long by up to `crush_stroke_tol_mm`. In a run that ends before the impactor stops it is the stroke so far.
- `crush_complete` is 1 when the impactor has stopped (judged on unrounded values) and the time history is complete. Simkivo ranks, compares and learns from such runs only. A history is incomplete when its first sample is after the contact, when more than two output intervals are missing at the start, at the end or in one place, or when it has fewer than two samples; the run page then says so. Without the start, the crush is not given at all.
- `peak_force_kN` is the peak of a 0.3 ms moving average, `peak_force_raw_kN` the peak without it (103 and 167 kN in the test fixture). Within 0.15 ms of the start and the end of the run the average reads low.
- Checks, shown with the run and without a limit: `energy_error_pct` (the solver's ERROR column, which leaves out contact and hourglass energy), `energy_balance_error_pct` (from the time history, with contact and hourglass energy), `hourglass_energy_ratio`, `contact_energy_ratio` (at the end) and `contact_energy_max_ratio`, all over the internal energy at the end, `added_mass_pct` (of the tube), the largest interval and the rows left out of the time history, and `base_force_work_ratio`. The last is the work of the charted curve, the force at the fixed base over the travel of the impactor, over the energy the impactor lost. The two are not at the same point, so it need not be 1: a delay between them moves it away. Altair's Radioss help gives [guidance on such values](https://help.altair.com/hwsolvers/rad/topics/solvers/rad/faq_rad_results_checking_r.htm); its limits are for shares of the total energy, not of the internal energy. In 191 stored runs (10 m/s, 0.5 mm gap) `energy_balance_error_pct` was at most 0.84 % in size, the solver's error at most 1.1 % and contact energy at most 1.1 % of the internal energy (0.9 % at the end). A small error does not mean that the mesh is fine enough: see the element sizes above.

Note: OpenFOAM tutorial `controlDict` files may define function objects inline. Edits to separate files such as `system/forceCoeffs` are then ignored. Simkivo edits `functions/<name>` in `controlDict` with `foamDictionary` and checks that the change was applied.
