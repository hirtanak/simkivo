# Licensing of Simkivo 0.9.0

Record of the change from GPL-3.0-only to MIT OR Apache-2.0, 2026-12-31. It is an engineering record, not legal advice; no lawyer has reviewed it.

## Decision

The copyright holder, Hiroshi Tanaka (`hirtanak`), decided on 2026-12-31 to align Simkivo with MeshNavo (MIT OR Apache-2.0) in this release (plan: [meshnavo-integration.md, section 6](meshnavo-integration.md)). Releases up to 0.8.0 keep GPL-3.0-only; that grant is not withdrawn.

| Part | License | Reason |
|---|---|---|
| Everything not listed below | MIT OR Apache-2.0 | Written for Simkivo, as far as the checks below show |
| `packages/simkivo-gmsh` | GPL-3.0-only | Uses the Gmsh Python API |
| `solvers/openfoam` | GPL-3.0-only | `les/` and the motorBike scripts are adapted from OpenFOAM tutorials (GPL-3.0); the directory is kept under one license |
| `step_shell.py`, `test_step_shell.py` in `packages/simkivo-model` | MIT | From MeshNavo, MIT selected; notice in `LICENSES/MeshNavo-MIT.txt` |

## Gmsh is left out

Decision of the owner, 2026-12-31: Simkivo neither distributes Gmsh nor supports offering it over a network. The conditions for that are hard to meet for a server application (below).

- `uv sync` and `uv run` do not install Gmsh or `simkivo-gmsh`. The release has no `simkivo-gmsh` package, and the workflow stops when the dependency list names Gmsh.
- The crash box is meshed with MeshNavo (MIT OR Apache-2.0) by default. No run changes its mesher: runs from before 0.9.0 used Gmsh, and repeating or extending them needs Gmsh. Without it such a case is refused, because another mesher gives other meshes and other results.
- `bench_cylinder` needs Gmsh and is refused without it.
- Every release is still tested with Gmsh (all tests, and cases solved on the dev clusters), so that earlier runs stay reproducible. These tests run in CI; nothing of Gmsh goes into the release.
- "Left out" is about the packages (wheels and source distributions) attached to the release and about what `uv sync` installs. The source of `simkivo-gmsh` stays in the repository, and so in the Git tag and in the source archives GitHub makes of it, under GPL-3.0-only. It contains no part of Gmsh. Anyone can add it for their own use (`uv sync --group gmsh`), on their own responsibility.

What to consider with Gmsh added:

- **One process, two wheels.** `simkivo_model.meshers` imports `simkivo_gmsh` in its own process, and `simkivo_gmsh` imports `simkivo_model` and Gmsh. That they are separate wheels does not show that they are independent works. Treat such an installation as one combined work.
- **Passing it on** (an image, an appliance, a copy for a customer): the recipient gets the whole combination under GPL-3.0 and AGPL-3.0 conditions, with the Corresponding Source (sections 4 to 6), that of the Gmsh binaries included. Not supported by this project.
- **Use over a network.** Simkivo is a server: people use the meshing through the dashboard, the API and MCP. Section 13 of GPL-3.0 allows linking with AGPL-3.0 code and says that the AGPL's section 13 on network interaction then applies to the combination as such. Under that section, whoever *modifies* the program must prominently offer all users who interact with it remotely the Corresponding Source of their version, free of charge. Whether combining, configuring or extending Simkivo counts as modifying is a legal question. Simkivo does not show such an offer. Do not offer an installation with Gmsh to others unless you have settled this yourself.

## What was checked

- **Authors.** Commits on `main` are by `hirtanak`, by coding agents working for him (`Claude`, `agent:freehand`) and by Dependabot (version updates only). No outside contributor was found.
- **Third-party text in the repository.** Searched for copyright, license and origin notes. Found: the OpenFOAM and MeshNavo parts above. The files adapted from OpenFOAM tutorials name the tutorial and say that they were modified. Reference values in the bench suites are cited with their sources.
- **Next.js template.** Five icons of the project template (`file`, `globe`, `next`, `vercel`, `window.svg`; MIT, Vercel) were in `apps/dashboard/public` without their notice. Nothing used them; they were removed in 0.9.0. They remain in the history and in earlier releases. Next.js itself is an npm dependency with its own license file.
- **Videos and pictures** (`docs/assets`):

  | File | Added | Content |
  |---|---|---|
  | `simkivo-overview.mp4`, `-poster.jpg` | 2026-12-03, `df402bf` | Title cards, dashboard recordings, results of own runs |
  | `simkivo-updates-v0.4.mp4`, `-poster.jpg` | 2026-12-06, `10bc7fe` | The same kind; LLM bench report |
  | `simkivo-surrogates-v0.5.mp4` | 2026-12-10, `4740693` | The same kind; pressure on the motorBike |
  | `simkivo-icon.png` | 2026-12-17, `5f3c7f8` | Simkivo's icon |

  The owner confirmed on 2026-12-31 that all of them are his own work; they are MIT OR Apache-2.0 like the code. They have no sound track. Some show the motorBike geometry of the OpenFOAM tutorials (GPL-3.0) and name other products: that geometry and those trademarks are not covered by this license. The videos were made before 0.9.0, and some still say GPL-3.0.
- **Gmsh.** `simkivo-gmsh` is the only package that imports or requires it; a test checks this. `simkivo-model` loads the package only for a case Gmsh meshes, and says how to install it when it is missing. CI builds a crash box in the default installation, starts and restarts the API there and checks that Gmsh stays away, and installs the wheels with and without Gmsh. `scripts/check_dist.py` checks the license, license files and dependencies of every built package, in CI and before a release.
- **Gmsh's own license.** Gmsh is GPL-2.0-or-later. Version 5.0.0 adds AGPL-3.0-or-later parts, and its `CREDITS.txt` says that builds containing them, such as the official binary packages, are as a whole under the AGPL. The PyPI metadata of 5.0.0 says AGPLv3+; that of 4.15.2 says GPLv2+. `uv.lock`, which also covers the optional groups, holds 5.0.0 since 2026-12-24; Simkivo 0.8.0 was released with 4.15.2. GPL-3.0 section 13 allows combining GPL-3.0 with AGPL-3.0 code.
- **Other Python dependencies** (the packages in `uv.lock`, from their metadata): permissive, except AsyncSSH (EPL-2.0 OR GPL-2.0-or-later, used under EPL-2.0), CasADi (LGPL-3.0-or-later, through CadQuery) and certifi (MPL-2.0). They are installed separately and are not part of Simkivo's packages.
- **JavaScript dependencies** (`package-lock.json`): permissive, except the optional prebuilt `libvips` of sharp (LGPL-3.0-or-later) and `caniuse-lite` (CC-BY-4.0). Not included in this repository.
- **Solvers.** OpenFOAM, OpenCourant, CalculiX and SU2 are separate programs started by scripts on the clusters. They are not in the repository; the SU2 tutorial files and the OpenCourant samples are downloaded when used.

## Limits

- The dependency licenses are what the packages' metadata says. That is an inventory, not a clearance of their contents. Each release has the lists of dependencies as CycloneDX files (`sbom-python.cdx.json`, `sbom-dashboard.cdx.json`).
- The search for third-party text finds what is marked or known. It does not prove that nothing else was copied.
- The record for the MeshNavo files ([meshnavo-integration.md](meshnavo-integration.md)) keeps its own scope and is not widened by this one.
