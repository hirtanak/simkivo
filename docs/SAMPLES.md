# Sample cases: run examples and how to reproduce them

[日本語版はこちら / Japanese](SAMPLES.ja.md) · Setup first: [SETUP.md](SETUP.md)

Simkivo ships six sample cases. The run results themselves are not in the repository (they are large and specific to the machine that produced them). The repository contains the product definitions and solver scripts that produce them, and the reference values in the tables below.

| Sample | Product | Solver | What it shows | Size and time (reference) |
|---|---|---|---|---|
| Crash box | `crashbox` | OpenCourant | Parametric shell model, axial impact, crush KPIs | 4 ranks, under 1 min |
| Ahmed body | `ahmed` | OpenFOAM simpleFoam | External aero, validation against experiment | 4 ranks, about 200k cells, a few min |
| **A** Transient motorBike | `motorbike_les` | OpenFOAM pimpleFoam (DDES) | 10 s of unsteady flow, force history, flow animations | 8 ranks, 806k cells, about 6.5 h |
| **B1** Windscreen study | `motorbike_screen` | OpenFOAM simpleFoam | 11-case design study, Pareto front, ranking | 4 ranks, about 360k cells, 3 to 5 min per case |
| **C1** Water splash | `motorbike_splash` | OpenFOAM interFoam (VOF) | Free-surface animation, impact loads | 5 ranks, 30k to 75k cells (adaptive), about 25 min |
| Chat study | `crashbox` | OpenCourant | The LLM assistant plans, submits and ranks a study | 5 runs, about 2 min |

Reference times come from the local Docker development clusters on an Apple silicon machine (section 6 of SETUP.md). Real clusters are usually faster per rank.

## 1. Before you start

1. Finish [SETUP.md](SETUP.md): the server is running (`scripts/services.sh start`), you have a login (`uv run simkivo-api user add NAME`), and `uv run simkivo check CLUSTER` shows only `[ok]` for the cluster you will use.
2. OpenFOAM v2606 must be on the cluster for every sample except the crash box. The crash box samples need OpenCourant (`simkivo deploy-solvers CLUSTER --opencourant`).
3. Give long runs enough walltime. The products request their own walltime (24 h for A and C1, 2 h otherwise), so the cluster's queue must allow it.

Commands are run from the repository root on the Simkivo server.

## 2. motorBike samples A, B1 and C1 (one script)

`examples/samples_motorbike.py` submits the samples through the API, so they appear in the dashboard exactly like runs you start yourself.

```bash
# see what would be submitted (no login needed)
uv run python examples/samples_motorbike.py --dry-run

# first try: short versions, about 65 min in total on the dev clusters
uv run python examples/samples_motorbike.py --user NAME --quick --wait

# the full samples as published
uv run python examples/samples_motorbike.py --user NAME --wait
uv run python examples/samples_motorbike.py --user NAME --only b1        # one sample
uv run python examples/samples_motorbike.py --user NAME --cluster mycluster --ntasks 16
```

| Option | Meaning |
|---|---|
| `--user NAME` | Dashboard login that will own the runs. The password comes from `$SIMKIVO_PASSWORD` or is asked for |
| `--only a b1 c1` | Which samples to submit (default: all three) |
| `--cluster NAME` | Run everything on this cluster. The default is the Docker dev clusters: A and C1 on `dev-slurm`, B1 on `dev-pbs` |
| `--ntasks N` | MPI ranks for every run (default: 8 for A, 4 for B1, 5 for C1) |
| `--quick` | Short versions: A 1 s of physical time, B1 baseline + 3 designs × 100 iterations, C1 0.5 s |
| `--wait` | Wait for all runs and print their KPIs |

Measured with `--quick` on the dev clusters:

| Run | Time | Result |
|---|---|---|
| B1 (4 cases) | about 2 min each | baseline Cd 0.414 (full run: 0.415) |
| A (1 s) | 62 min, most of it meshing and initialisation | Cd mean 0.428 over 0.5 to 1 s |
| C1 (0.5 s) | 3 min, after A on the same cluster | peak load 3.13 kN, as in the full run (the peak is at 0.33 s) |

The B1 designs come from a Latin hypercube with a fixed seed, so every installation gets the same 10 designs (D01 to D10). `--quick` uses the first three.

### A: transient motorBike, 10 s DDES

- **Setup:** the OpenFOAM `motorBike` tutorial geometry at 20 m/s. snappyHexMesh to 806k cells, 300 steady iterations to initialise, then pimpleFoam with DDES, adaptive time step (max Courant number 1.5) up to 10 s. Time averaging starts at 2 s.
- **Dashboard:**
  - Charts: Cd(t) and Cl(t).
  - Live progress while running.
  - 3D views: mid-plane velocity and Cp animation from the side, body-surface pressure animation, and final vortex surfaces (Q-criterion).
- **Reference result:**

| KPI | Value |
|---|---|
| Mean Cd (2 to 10 s) | 0.4235 |
| Cd RMS | 0.0069 |
| Mean Cl | 0.0695 |
| Dominant lift frequency | 1.75 Hz (Strouhal number 0.124 on the wheelbase) |
| Time steps / wall time | 52,024 / 6.5 h on 8 ranks |

### B1: windscreen design study (11 cases)

- **Setup:** the tutorial bike's windscreen is replaced by a parametric screen (CadQuery) with three parameters:
  - length 0.10 to 0.35 m
  - rake angle 25 to 55°
  - width 0.25 to 0.45 m

  Designs closer than 5 cm to the helmet are rejected. Each case runs 500 steady iterations at 20 m/s, with the forces on the whole bike, the rider and the helmet recorded separately.
- **Dashboard:** open `/study?product=motorbike_screen&prefix=B1`. It shows:
  - Cd against helmet Cd with the Pareto front
  - one sensitivity chart per parameter
  - the ranking table
- **Reference result:**

| Case | Length (m) | Rake (°) | Width (m) | Cd | Helmet Cd |
|---|---|---|---|---|---|
| Stock screen | – | – | – | 0.415 | 0.0017 |
| D05 (lowest Cd) | 0.11 | 52 | 0.37 | **0.413** | 0.0016 |
| D10 (Pareto) | 0.32 | 48 | 0.40 | 0.481 | 0.0008 |
| D04 (most shielding) | 0.34 | 36 | 0.36 | 0.508 | **−0.0057** |

Drag and wind shielding trade off: a long, upright screen raises total Cd but puts the helmet in the low-pressure wake (negative helmet Cd).

### C1: water dumped on the motorBike

- **Setup:** based on the OpenFOAM `interFoam/RAS/motorBike` tutorial. A water block 2 m long, 1 m wide and 0.25 m thick (about 500 kg) falls from 1.5 m onto the bike. The VOF method is used, with the mesh refined dynamically at the interface.
- **Dashboard:**
  - Chart: downward load on bike + rider and on the rider alone.
  - 3D: water-surface animation (51 frames, coloured by velocity) over the grey bike.
- **Reference result:**

| KPI | Value |
|---|---|
| Peak downward load, bike + rider | 3.13 kN at t = 0.33 s |
| Peak downward load, rider | 1.24 kN |
| Impulse, bike + rider | 430 N·s |
| Final cell count | 72,958 |
| Wall time | 24 min on 5 ranks |

Around t = 0.6 s an upward load of up to 4 kN appears, most likely water rebounding from the floor onto the underside. The KPIs report the downward peak only.

**Keep the domain decomposition as shipped** (slabs along x, like the tutorial). A run with a different decomposition on 8 ranks diverged at t = 0.41 s.

## 3. Crash box and Ahmed body

These two can be run from the dashboard or with the scripts in `examples/`.

**From the dashboard:** New run → choose the product → set the parameters → choose the cluster → Build and submit.

**With the scripts:** these call the cluster directly and print the KPIs. The results do not appear in the dashboard.

```bash
uv run python examples/p2_crashbox.py --cluster dev-slurm                    # plain, beads, t2.0
uv run python examples/p2_ahmed.py --cluster dev-pbs --angles 25 35 --iterations 400
```

Use `--config PATH` for your own `clusters.yaml`, and `--mesher gmsh` to mesh the crash box with Gmsh (after `uv sync --group gmsh`).

**Crash box** 60 × 60 × 200 mm, DP590-like steel, 50 kg at 10 m/s (2.5 kJ), 5 mm elements. These are the results of versions up to 0.8.0, meshed with Gmsh 4.15.2. With MeshNavo, the default since 0.9.0, the tubes without beads give the same; for beads see the [comparison](validation/0.9.0-release-qualification.md):

| Variant | Absorbed energy | Crush | Peak force | Mean force | CFE |
|---|---|---|---|---|---|
| plain (t = 1.6 mm) | 2466 J | 24.0 mm | 212 kN | 103 kN | 0.48 |
| beads (crush triggers) | 2461 J | 53.3 mm | **103 kN** | 46 kN | 0.45 |
| t = 2.0 mm | 2468 J | 16.5 mm | 273 kN | 149 kN | 0.55 |

**Ahmed body** at 40 m/s, about 200k cells, 400 iterations:

| Slant angle | Cd (computed) | Cd (experiment, Ahmed 1984) |
|---|---|---|
| 25° | 0.281 | 0.285 |
| 35° | 0.283 | 0.260 |

## 4. Chat: let the assistant run a study

With an LLM configured (SETUP.md, section 4), open **Chat** and ask, for example:

> Based on the plain t1.6 crash box, run a study with the wall thickness from 1.4 to 2.2 mm (4 designs) on dev-pbs, then tell me which has the lowest peak force and how that trades off against absorbed energy.

The assistant:

1. Looks up the base run.
2. Proposes the designs and stops for your approval (one approval for the whole batch).
3. Waits for the runs, ranks them, and answers with a table.

With `qwen3.5:35b-a3b` this took about 2 minutes. The thinnest wall (1.4 mm) gave the lowest peak force (183 kN, −14 %) with almost the same absorbed energy. Submitting and cancelling jobs always needs your approval.

## 5. Reproducing on your own cluster

- Results depend slightly on the rank count, the decomposition and the OpenFOAM build. Expect differences in the third digit of Cd, and larger ones in transient quantities such as peak loads and frequencies.
- For the full A run, make sure the queue allows a 24 h walltime and that about 1 GB of results can be copied back.
- `price_per_core_hour` in `clusters.yaml` makes every run show an estimated cost. Every run shows its core-hours.
- To remove sample runs, use Delete on the run page. This removes the local results. The job directory on the cluster stays under `workdir_root`.
