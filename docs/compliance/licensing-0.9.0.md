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
| Videos and pictures in `docs/assets` | GPL-3.0-only | Published so, and two of the videos say so; not relicensed (see below) |

## Installations with Gmsh

The license of Simkivo's own code is one thing, the conditions for an installation another. MIT and Apache-2.0 allow combining the code with GPL and AGPL software; the combination then also has to meet those licenses.

| Installation | Contains | Consider |
|---|---|---|
| Without Gmsh (`UV_NO_GROUP=gmsh`) | No Gmsh and no `simkivo-gmsh` | MIT or Apache-2.0, and the licenses of the dependencies |
| With Gmsh (`uv sync`, the default) | `simkivo-gmsh` (GPL-3.0-only), Gmsh 5.0.0 binaries (AGPL-3.0-or-later) | Also the GPL and the AGPL, as below |

- **One process, two wheels.** `simkivo_model.meshers` imports `simkivo_gmsh` in its own process, and `simkivo_gmsh` imports `simkivo_model` and Gmsh. That they are separate wheels does not show that they are independent works. Treat an installation with Gmsh as one combined work.
- **Passing it on** (an image, an appliance, a copy for a customer): the recipient gets the whole combination under GPL-3.0 and AGPL-3.0 conditions, with the Corresponding Source (sections 4 to 6), that of the Gmsh binaries included.
- **Use over a network.** Simkivo is a server: people use the meshing through the dashboard, the API and MCP. Section 13 of GPL-3.0 allows linking with AGPL-3.0 code and says that the AGPL's section 13 on network interaction then applies to the combination as such. Under that section, whoever *modifies* the program must prominently offer all users who interact with it remotely the Corresponding Source of their version, free of charge. Running unmodified software for oneself does not trigger it. Whether combining, configuring or extending Simkivo counts as modifying is a legal question. The careful way, when people outside your organization (or users to whom you do not give the source anyway) use an installation with Gmsh: offer them the source of exactly the version you run, with your changes. Simkivo does not show such an offer by itself.
- **Proprietary products or services with Simkivo inside**: use the installation without Gmsh, or get qualified legal advice first. Calling Gmsh as an independent program that exchanges files would make a clearer technical boundary, but would not settle the question by itself either. It is not implemented.
- **Existing studies.** Leaving Gmsh out does not switch anything to MeshNavo: a case that needs Gmsh is refused, because another mesher gives other meshes and other results.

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

  The videos were looked at in still pictures 6 s apart: no third-party footage was seen, and they have no sound track. Some show the motorBike geometry of the OpenFOAM tutorials (GPL-3.0) and name other products (their trademarks). Who drew the icon, and which fonts and tools were used, is not recorded. They therefore stay under GPL-3.0-only and are in none of the packages.
- **Gmsh.** `simkivo-gmsh` is the only package that imports or requires it; a test checks this. `simkivo-model` loads the package only for a case Gmsh meshes, and says how to install it when it is missing. CI builds a crash box with MeshNavo in an installation without Gmsh, starts and restarts the API there and checks that Gmsh stays away, and installs both variants from the wheels. `scripts/check_dist.py` checks the license, license files and dependencies of every built package, in CI and before a release.
- **Gmsh's own license.** Gmsh is GPL-2.0-or-later. Version 5.0.0 adds AGPL-3.0-or-later parts, and its `CREDITS.txt` says that builds containing them, such as the official binary packages, are as a whole under the AGPL. The PyPI metadata of 5.0.0 says AGPLv3+; that of 4.15.2 says GPLv2+. `uv.lock` holds 5.0.0 since 2026-12-24; Simkivo 0.8.0 was released with 4.15.2. GPL-3.0 section 13 allows combining GPL-3.0 with AGPL-3.0 code.
- **Other Python dependencies** (the packages in `uv.lock`, from their metadata): permissive, except AsyncSSH (EPL-2.0 OR GPL-2.0-or-later, used under EPL-2.0), CasADi (LGPL-3.0-or-later, through CadQuery) and certifi (MPL-2.0). They are installed separately and are not part of Simkivo's packages.
- **JavaScript dependencies** (`package-lock.json`): permissive, except the optional prebuilt `libvips` of sharp (LGPL-3.0-or-later) and `caniuse-lite` (CC-BY-4.0). Not included in this repository.
- **Solvers.** OpenFOAM, OpenCourant, CalculiX and SU2 are separate programs started by scripts on the clusters. They are not in the repository; the SU2 tutorial files and the OpenCourant samples are downloaded when used.

## Limits

- The dependency licenses are what the packages' metadata says. That is an inventory, not a clearance of their contents. Each release has the lists of dependencies as CycloneDX files (`sbom-python.cdx.json`, `sbom-dashboard.cdx.json`).
- The search for third-party text finds what is marked or known. It does not prove that nothing else was copied.
- The record for the MeshNavo files ([meshnavo-integration.md](meshnavo-integration.md)) keeps its own scope and is not widened by this one.
