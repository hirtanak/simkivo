<p align="center"><img src="docs/assets/simkivo-icon.png" width="96" height="96" alt="Simkivo"></p>

# Simkivo

[日本語](README.ja.md) · [![CI](https://github.com/hirtanak/simkivo/actions/workflows/ci.yml/badge.svg)](https://github.com/hirtanak/simkivo/actions/workflows/ci.yml)

[![Simkivo overview video (60 s) — click to play](docs/assets/simkivo-overview-poster.jpg)](docs/assets/simkivo-overview.mp4?raw=true)

▶ **[Overview video (60 s, MP4)](docs/assets/simkivo-overview.mp4?raw=true)**: dashboard pages, integrated solvers, and a run from login to results.

▶ **[New in v0.5.0: surrogate models (60 s, MP4)](docs/assets/simkivo-surrogates-v0.5.mp4?raw=true)**: learn a study's KPIs from its runs, judge the accuracy, screen 20,000 designs, check the picks with the solver; GPU training on a GTX 1070 and what comes next (Japanese captions).

▶ **[What's new, v0.1.0 → v0.4.0 (30 s, MP4)](docs/assets/simkivo-updates-v0.4.mp4?raw=true)**: design studies, Azure CycleCloud, Bayesian optimisation and job arrays, single sign-on and sharing, the LLM bench (Japanese captions).

**Simkivo** (シムキボ) is an integrated HPC simulation platform, version **0.9.0**. It:

- turns product parameters into CAD, meshes and solver cases: OpenCourant for crash, OpenFOAM for CFD
- runs them on Slurm, PBS or Kubernetes clusters over SSH: on-premises, Azure CycleCloud or AWS ParallelCluster
- shows KPIs, charts and 3D results in a web dashboard

Design studies keep the search for a better design together: trials of runs (a DOE, hand-picked designs, a refinement around the best ones, designs suggested by Bayesian optimisation, or designs picked with a surrogate model that predicts thousands of designs in milliseconds), sent as job arrays, with a Pareto view and a budget, and shared with colleagues. An LLM chat assistant, local (Ollama), the Claude API or the OpenAI API, can propose design changes, submit runs and trials (after your approval) and compare the results. The LLM bench measures how well each model does that, against reference solutions ([first results](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark)).

| Area | What it does |
|---|---|
| Products | Parametric models with JSON Schema forms: crash box, Ahmed body, motorBike windscreen, transient motorBike, water splash; verification products with reference solutions (cantilever beam, parallel-plate channel, DFG cylinder) and optimisation benchmarks (beam section, 10-bar and 25-bar trusses, RAE 2822 airfoil) |
| CAD and mesh | CadQuery, Gmsh, snappyHexMesh; optionally MeshNavo for the crash box |
| Solvers | OpenCourant (OpenRadioss community continuation), OpenFOAM v2606; optionally CalculiX 2.24 and SU2 8.5.0 |
| Clusters | Slurm, PBS and Kubernetes over SSH, readiness check, solver deployment, cloud start and stop, idle stop, core-hour and cost display |
| Terminal | Browser SSH terminal on Azure CycleCloud clusters (scheduler node, a run's job directory or compute node) in a new tab; opt-in per login, every session logged and recorded. As each person's own Linux account (default on new Azure clusters) or the cluster's shared one |
| Cloud | Azure CycleCloud servers and Slurm / OpenPBS clusters created from the dashboard: read-only checks, a priced plan to approve, a dedicated resource group, AMD-first VM sizes, Spot compute nodes, Slurm / OpenPBS clusters on their own or with a new server; stop keeps the scheduler disks for the next start, delete removes them |
| Dashboard | Run list with live state, run detail with live progress, charts and 3D animations, comparison, retry and resume of failed runs, fetching results again after a lost connection, chat (delete a conversation from its list) |
| API and MCP | Personal API tokens (read / write / admin scopes, expiry, rate limit) for scripts and CI; an MCP server at `/api/mcp` so AI assistants (Claude Code, Claude Desktop, ...) read runs and studies and propose runs, which wait for your approval in the dashboard; OpenAPI at `/api/docs` |
| Operations | JSON Lines logs per kind (app, access, LLM, cloud, audit) with request ids and masked secrets, shipped to VictoriaLogs by Vector or syslog (switchable, each record once, backfill); an audit trail page; LLM usage per user and model; `/api/healthz` and `/api/readyz`; scheduled database backups; `simkivo-api doctor` |
| Studies | Studies with trial threads (DOE, hand-picked, refine around the best, suggested by Bayesian optimisation with predicted KPIs), surrogate models (Gaussian process or neural-network ensemble, optionally trained on a GPU host; cross-validated accuracy, what-if, screening of 20,000 designs, predicted vs computed), surface-field surrogates (the pressure on every face of a design not computed yet, POD + GP or a neural field trained on the GPU host, shown in 3D with the drag per surface group), trials as job arrays, Pareto front for objectives in either direction, per-study budget (cost and run count), chats per study |
| Users | Single sign-on (OpenID Connect) or local passwords, administrators, studies shared with users or groups as viewer or editor, chats shared read-only |
| LLM | Ollama (local models), the Claude API or the OpenAI API, kept apart by an offline / online / hybrid mode (offline by default); tool calling with schema validation and approval gates |
| LLM bench | How well LLMs run a CAE request from a conversation to a verified result: scripted conversations (Japanese / English), checks on six axes against reference solutions and the runs, resumable runs with budgets and estimates, reports in English and Japanese (HTML, PDF) |

## Documentation

| Document | Contents |
|---|---|
| [docs/SETUP.md](docs/SETUP.md) | Architecture, required resources, ports, address and access settings, authentication, installation from scratch |
| [docs/SAMPLES.md](docs/SAMPLES.md) | The sample cases, reference results and how to reproduce them |
| [docs/BENCH.md](docs/BENCH.md) | The LLM bench: how it works, scoring, commands, adding a case |
| [docs/MCP.md](docs/MCP.md) | API tokens and the MCP server: scopes, connecting a client, tools, approvals |
| [docs/OPERATIONS.md](docs/OPERATIONS.md) | Logs, shipping to VictoriaLogs (Vector, syslog), audit trail, health checks, backups, `simkivo-api doctor` |
| [docs/AUTOSIM.md](docs/AUTOSIM.md) | Exporting a study's time histories for AutoSim, and the shared scoring of trajectory models |
| [SECURITY.md](SECURITY.md) | Security model and how to report a vulnerability |
| [CHANGELOG.md](CHANGELOG.md) | Release notes |
| [docs/CI.md](docs/CI.md) | CI/CD workflows, releases and repository settings |

## Repository layout

| Directory | Contents |
|---|---|
| [`packages/simkivo-scheduler`](packages/simkivo-scheduler) | Slurm, PBS and Kubernetes adapters, SSH transport, cloud providers, cluster check, CLI `simkivo` |
| [`packages/simkivo-cloud`](packages/simkivo-cloud) | Cloud provisioners (Azure CycleCloud): create and delete servers and clusters, plans with prices |
| [`packages/simkivo-llm`](packages/simkivo-llm) | LLM providers (Ollama, Claude API, OpenAI API), tool-calling loop |
| [`packages/simkivo-bench`](packages/simkivo-bench) | LLM bench: suites of cases, harness, checks, reports, CLI `simkivo-bench` |
| [`packages/simkivo-model`](packages/simkivo-model) | Product parameters → CadQuery → mesh → solver cases, KPIs |
| [`packages/simkivo-gmsh`](packages/simkivo-gmsh) | Meshing with Gmsh, a package of its own because it is GPL-3.0-only |
| [`services/api`](services/api) | FastAPI backend: run lifecycle, KPIs, 3D meshes, live events, chat agent |
| [`apps/dashboard`](apps/dashboard) | Next.js dashboard |
| [`solvers`](solvers) | Solver wrappers run on the clusters, OpenCourant installer, sample download script |
| [`infra/dev-cluster`](infra/dev-cluster) | Local Slurm and PBS clusters in Docker for development |
| [`infra/k8s`](infra/k8s) | Kubernetes: job image, account and rights, development cluster with kind |
| [`infra/web`](infra/web) | HTTPS and login for LAN access |
| [`infra/macstudio-llm-lan`](infra/macstudio-llm-lan) | Helper that exposes Ollama on a Mac to selected LAN clients only |
| [`examples`](examples) | Cluster registry examples and sample scripts |

## Quick start (development)

```bash
uv sync && uv run pytest
infra/dev-cluster/setup-keys.sh && docker compose -f infra/dev-cluster/compose.yaml up -d --build
(cd apps/dashboard && npm ci && npm run build)
uv run simkivo-api user add USERNAME
scripts/services.sh start                      # https://localhost:8443
```

See [docs/SETUP.md](docs/SETUP.md) for the full procedure, including OpenCourant, TLS and real clusters.

## Status and known limitations (v0.9.0)

- **AutoSim trajectory programs are checked, not sandboxed.** A program imported from AutoSim runs in a separate process with a time limit, after static checks and an administrator's review of its code; the process itself can still reach the network and the file system. Programs are enabled per design group only where they pass the acceptance limits: since 0.7.1 design subgroups (for example a bead on all four walls) are judged too. Approved again on 28 crash box acceptance designs, the first program passes only for designs with no bead: beads on all four walls miss the peak by 11.8 %, too few other one-bead designs remain to judge, and two beads fail (worst crush error up to 43 %), so every beaded design is marked out of scope. A GP is shown next to each prediction (fixed in 0.7.1: it now scales its inputs). Only `crashbox` has trajectories so far.

- **Surface-field surrogates are estimates, for `motorbike_screen` so far.** On an 80-design screen DOE computed on the Docker Slurm cluster, the neural field reproduced held-out runs' Cp within 14 % overall (17 % on the screen) and their pressure drag within 0.7 % on average; it trained in 30 min on an NVIDIA GTX 1070. Since 0.6.1 the field is averaged over the last 200 iterations, which cuts the solver's own wobble from 5–7 % to about 1 %; re-measured with averaged fields, POD + GP improved from 16 % to 15 % overall (screen 27 % to 23 %) and the neural field stayed at about 14 %: most of the error is the model's and the data's. Other products need a surface field and CAD of the parts they change.

- **Surrogates are estimates.** Gaussian-process and neural-network surrogates of a study's KPIs were verified on the Docker Slurm cluster (crash box: predictions of four screened designs within 0.1 % of the computed absorbed energy and 0.5 % of the peak force), and neural networks were trained on an NVIDIA GTX 1070 host over SSH. They learn scalar KPIs only, need a DOE first, and are as good as their cross-validated accuracy says; check what they pick with the solver.

- **Azure CycleCloud is new.** Creating a CycleCloud server and Slurm and OpenPBS clusters, stopping, starting and deleting them have been tested in Azure (japaneast), with the crash box on 8 ranks over 2 nodes on Slurm (Ubuntu 22.04, Open MPI 4.1.2) and OpenPBS (AlmaLinux 8, HPC-X), the Ahmed body (OpenFOAM) on Slurm, and nodes booted from a prebuilt node image. InfiniBand sizes are not verified yet. Only Azure can be created from the dashboard.
- **AWS ParallelCluster is experimental.** Its provider (start, stop and status of an existing cluster) has only been tested against mocked responses.
- **Verified environment.** End-to-end runs have been verified on the bundled Docker development clusters (Slurm 21.08, OpenPBS 23.06, Ubuntu 22.04, OpenFOAM v2606, Open MPI 4.1.2) with the server on macOS (Apple silicon). Since 0.7.2 also a physical on-premises Slurm cluster (Slurm 26.05, Rocky Linux 9, Open MPI 4.1.1, two x86_64 nodes), connected through the new API, with the crash box on 16 ranks over 2 nodes and a short Ahmed body run. Since 0.7.3 also Kubernetes 1.37 on the same machines (kubeadm, containerd, Calico, an NFS volume), one x86_64 node: the crash box on 8 ranks gives the same KPIs as on Slurm, a short Ahmed body, a study of four designs as one indexed Job, and cancelled, timed-out, out-of-memory and oversized jobs. Since 0.7.4 also both nodes of that Kubernetes cluster: the crash box on 16 ranks over 2 nodes gives the same KPIs, the motorBike case ran with 8 ranks on each node, and cancelled, timed-out, out-of-memory and too large jobs and several runs waiting for the same nodes ended as they should. Managed Kubernetes services (AKS, EKS) and physical PBS clusters have not been tried yet.
- **Cloud LLMs only in the online or hybrid mode.** The Claude and OpenAI providers were used against the real APIs in the LLM bench; conversations then leave the site (see [SECURITY.md](SECURITY.md)).
- **LLM bench from the command line.** There is no dashboard page for it yet. Its suite has three cases (structural and CFD) and has been run on the Docker development cluster; a run asking for more ranks than its cluster has is refused before submission where the cluster's size is set (`max_tasks_per_node`, `max_nodes`), and otherwise cancelled as FAILED when the scheduler reports that it can never start.
- **Resume needs a restartable job script.** Only the transient motorBike (DDES) continues a stopped job from its last checkpoint; other products are retried from scratch.
- **Study budgets in money need a price.** The cost limit applies to clusters with `price_per_core_hour`; elsewhere only the run limit applies.
- **Trusted network only.** Simkivo is designed for a trusted internal network. It is not hardened for direct exposure to the Internet (see [SECURITY.md](SECURITY.md)).
- **Clusters are open unless restricted.** Every logged-in user can use a cluster until an administrator or the cluster's manager restricts it to its members (Clusters page, **Access**). Runs, studies and chats are private to their owner unless a study (or a study's chat) is shared. The browser terminal logs everyone in as the cluster's shared account, unless the cluster uses personal accounts (the default on new Azure clusters) ([docs/SETUP.md](docs/SETUP.md)).
- **Single sign-on tested with Keycloak and Microsoft Entra ID.** OIDC follows the standard; it was verified with Keycloak 26 and one Entra ID tenant (app roles; not sharing by Entra ID groups). Others are expected to work but have not been tried.
- **MCP clients.** The MCP server was tested with its own client (`simkivo-mcp`) and the protocol's handshake, tools, resources and prompts; connect other clients with care and give them `read` tokens unless they should propose runs.
- **LLM prompt injection.** Text that the chat assistant reads, such as run labels, could try to steer it. Submitting and cancelling jobs always stop for your approval, which limits the impact, but the risk is inherent to LLM agents.
- **OpenCourant and Open MPI.** The OpenCourant MPI build is verified with Open MPI 4.1.1 (Rocky Linux 9) and 4.1.2 (Ubuntu 22.04), and crashes with 4.1.6.
- **Documentation language.** Each component has an English README and a Japanese one (`README.ja.md`). Some code comments and test data are Japanese.

## License

Copyright (C) 2026 Hiroshi Tanaka

Simkivo is licensed under either of the [MIT license](LICENSE-MIT) or the [Apache License 2.0](LICENSE-APACHE), at your option (`MIT OR Apache-2.0`), except for these parts:

| Part | License |
|---|---|
| [`packages/simkivo-gmsh`](packages/simkivo-gmsh), the meshing with Gmsh | GPL-3.0-only |
| [`solvers/openfoam`](solvers/openfoam), wrappers and settings for OpenFOAM, partly adapted from its tutorials | GPL-3.0-only |
| `packages/simkivo-model/src/simkivo_model/step_shell.py` and its test, from MeshNavo | MIT |
| Videos and pictures in [`docs/assets`](docs/assets) | GPL-3.0-only, as published before |

There are two ways to install it ([docs/SETUP.md, 6.1](docs/SETUP.md#61-server)): with Gmsh (`uv sync`, the default) or without it (`UV_NO_GROUP=gmsh`). The license above is that of Simkivo's own code. An installation with `simkivo-gmsh` and Gmsh 5 also has to meet the GPL and the AGPL when you pass it on, and possibly when you let others use it over a network ([what to consider](docs/compliance/licensing-0.9.0.md#installations-with-gmsh)). Versions up to 0.8.0 were released under GPL-3.0-only and stay available under it. How the parts were checked: [docs/compliance/licensing-0.9.0.md](docs/compliance/licensing-0.9.0.md).

Unless you state otherwise, any contribution you intentionally submit for inclusion in the MIT OR Apache-2.0 parts, as defined in the Apache-2.0 license, is dual licensed in the same way, without additional terms or conditions.

## Trademarks and third-party software

- This offering is not approved or endorsed by OpenCFD Limited, producer and distributor of the OpenFOAM software via www.openfoam.com, and owner of the OPENFOAM® and OpenCFD® trade marks.
- OpenFOAM (GPL-3.0) and OpenCourant (AGPL-3.0) are run as separate programs on the clusters and are not included in this repository. `solvers/opencourant/install.sh` downloads the official OpenCourant release and checks its SHA-256.
- The OpenFOAM settings in `solvers/openfoam/les/` are adapted from the OpenFOAM tutorial `incompressible/pisoFoam/LES/motorBike`. The motorBike geometry and the `incompressible/simpleFoam/motorBike` and `multiphase/interFoam/RAS/motorBike` cases (used as templates by the steady aero and water-splash products) are copied from the user's OpenFOAM installation at run time and are not redistributed here.
- The OpenCourant QA models used as solver samples are © Siemens Industry Software Inc., licensed CC BY-NC 4.0 (non-commercial use only). They are not included in this repository. `solvers/opencourant/fetch_samples.sh` downloads them.
- OpenRadioss is a trademark of its respective owner. OpenCourant is an independent community continuation of OpenRadioss.
- Python and JavaScript dependencies keep their own licenses (see `uv.lock` and `apps/dashboard/package-lock.json`). Gmsh is GPL-2.0-or-later, and its 5.0.0 binary packages are as a whole AGPL-3.0-or-later; only `simkivo-gmsh` uses it. The optional MeshNavo is MIT OR Apache-2.0; `packages/simkivo-model/src/simkivo_model/step_shell.py` comes from that project (MIT, see `packages/simkivo-model/LICENSES`).

## Author

Hiroshi Tanaka ([@hirtanak](https://github.com/hirtanak))
