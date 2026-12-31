# Licensing of Simkivo 0.9.0

Record of the change from GPL-3.0-only to MIT OR Apache-2.0, 2026-12-31. It is an engineering record, not legal advice; no lawyer has reviewed it.

## Decision

The copyright holder, Hiroshi Tanaka (`hirtanak`), decided on 2026-12-31 to align Simkivo with MeshNavo (MIT OR Apache-2.0) in this release (plan: [meshnavo-integration.md, section 6](meshnavo-integration.md)). Releases up to 0.8.0 keep GPL-3.0-only; that grant is not withdrawn.

| Part | License | Reason |
|---|---|---|
| Everything not listed below | MIT OR Apache-2.0 | Own code |
| `packages/simkivo-gmsh` | GPL-3.0-only | Uses the Gmsh Python API |
| `solvers/openfoam` | GPL-3.0-only | `les/` and the motorBike scripts are adapted from OpenFOAM tutorials (GPL-3.0); the directory is kept under one license |
| `step_shell.py`, `test_step_shell.py` in `packages/simkivo-model` | MIT | From MeshNavo, MIT selected; notice in `LICENSES/MeshNavo-MIT.txt` |

## What was checked

- **Authors.** Commits on `main` are by `hirtanak`, by coding agents working for him (`Claude`, `agent:freehand`) and by Dependabot (version updates only). No outside contributor was found.
- **Third-party text in the repository.** Searched for copyright, license and origin notes. Found: the OpenFOAM and MeshNavo parts above, and five icons of the Next.js project template in `apps/dashboard/public` (Next.js is MIT; `next.svg` and `vercel.svg` show trademarks of Vercel). Reference values in the bench suites are cited with their sources. The videos and pictures in `docs/assets` were not examined.
- **Gmsh.** `simkivo-gmsh` is the only package that imports or requires it; a test checks this. `simkivo-model` loads the package only for a case Gmsh meshes, and says how to install it when it is missing. CI builds a crash box with MeshNavo in an installation without Gmsh.
- **Gmsh's own license.** Gmsh is GPL-2.0-or-later. Version 5.0.0 adds AGPL-3.0-or-later parts, and its `CREDITS.txt` says that builds containing them, such as the official binary packages, are as a whole under the AGPL. The PyPI metadata of 5.0.0 says AGPLv3+; that of 4.15.2 says GPLv2+. `uv.lock` holds 5.0.0 since 2026-12-24; Simkivo 0.8.0 was released with 4.15.2. GPL-3.0 section 13 allows combining GPL-3.0 with AGPL-3.0 code.
- **Other Python dependencies** (the packages in `uv.lock`, from their metadata): permissive, except AsyncSSH (EPL-2.0 OR GPL-2.0-or-later, used under EPL-2.0), CasADi (LGPL-3.0-or-later, through CadQuery) and certifi (MPL-2.0). They are installed separately and are not part of Simkivo's packages.
- **JavaScript dependencies** (`package-lock.json`): permissive, except the optional prebuilt `libvips` of sharp (LGPL-3.0-or-later) and `caniuse-lite` (CC-BY-4.0). Not included in this repository.
- **Solvers.** OpenFOAM, OpenCourant, CalculiX and SU2 are separate programs started by scripts on the clusters. They are not in the repository; the SU2 tutorial files and the OpenCourant samples are downloaded when used.

## Limits

- Whether separately installed packages that work together form one combined work is a legal question. Whoever passes on an installation that includes `simkivo-gmsh` and Gmsh should treat it as GPL/AGPL software.
- Licenses of dependencies were read from package metadata, not from every source file.
