# MeshNavo STEP-shell integration — provenance and license audit

- Date: 2026-12-31 (JST)
- Scope: [SimKivo PR #64](https://github.com/hirtanak/simkivo/pull/64), crash-box shell meshing only.
- Reviewed base: `05ecc7920c51aa7b2473bf55a064096f9ed7e1fd`.
- Reviewed implementation: `6e0eb127a4c116727461871810e9cc697e8f368c` (before this audit/notice-only amendment).
- Reviewer: OpenAI GPT, repository/source comparison and maintainer confirmation; not an independent legal opinion.
- Disposition: **provenance and license gate resolved for the in-scope files, subject to the stated evidence limits; conditional technical GO for an opt-in mesher, not a validated replacement for Gmsh.**

## 1. Rights-holder confirmation / 著作権者による確認

On 2026-12-31 the maintainer, Hiroshi Tanaka (`hirtanak`), confirmed that he holds the copyrights of both SimKivo and MeshNavo and instructed GPT to prepare, commit and review this provenance/license record. This follows the proposed MIT selection for the two transferred files. For the project-owned material in the scope of this record, this documents the owner's authorization to incorporate, adapt and redistribute the MeshNavo STEP-shell integration and its tests in SimKivo under MIT, retaining the copyright and permission notice. This is a record of the maintainer's confirmation, not a cryptographic signature or an assertion of ownership of third-party works.

2026-12-31、両プロジェクトの著作権を保有する旨を所有者本人が確認し、PR #64 の監査記録作成・反映・レビューを指示した。対象は下記の STEP シェル連携コードおよびテストに限る。MIT を選択して移植・改変・再配布し、著作権表示と許諾文を保持する。Gmsh、CadQuery、OCP その他第三者の権利を変更・再許諾するものではない。

This closes the outstanding *project-owned STEP-shell transfer rights and compared source scope* item cited in PR #64. The historical development record could not establish everything viewed during initial implementation; that evidence limitation is retained, not rewritten as a clean-room certification. Cylinder, rectangle/solid and other experimental integrations are outside this approval.

## 2. Immutable source identities

The transfer is from a historical, non-public MeshNavo integration snapshot, not from a Gmsh implementation and not from the publicly installed MeshNavo package itself. Only the identification metadata needed to trace the source is recorded here; the historical private audit and source are not republished.

Historical integration snapshot commit: `0e595a2cc17c36658b132caa1168beca406b5fe8`.

| Origin (historical integration snapshot) | Origin Git blob SHA-1 | Destination in SimKivo (relative to `packages/simkivo-model/`) | Reviewed destination blob (before notice amendment) |
|---|---|---|---|
| `integrations/simkivo/step_shell.py` | `05dcb3d373263b9a42c8f2bf26fcb48c878661c1` | `src/simkivo_model/step_shell.py` | `7beef6ba7a14ce48156d692e108af9095bc37070` |
| `integrations/simkivo/test_step_shell.py` | `9868a58f14ad368e74b2c80fb2d565a77f14e88c` | `tests/test_step_shell.py` | `7019a4f374684ff230c5c76d61b84ade1ba07e55` |
| `LICENSE-MIT` | `19404e3cdd1140161252ddceb7f241da9f3953a2` | `LICENSES/MeshNavo-MIT.txt` | `19404e3cdd1140161252ddceb7f241da9f3953a2` |

Public MeshNavo reference snapshot: [`664ff8a25018448ac7f572fa53baa42972673d6c`](https://github.com/hirtanak/MeshNavo/tree/664ff8a25018448ac7f572fa53baa42972673d6c). Its [2D implementation](https://github.com/hirtanak/MeshNavo/blob/664ff8a25018448ac7f572fa53baa42972673d6c/modules/mesh2d/src/lib.rs) has blob `f652cfc9882c06de1c0825a8e713869a9a0752dd`; its [MIT notice](https://github.com/hirtanak/MeshNavo/blob/664ff8a25018448ac7f572fa53baa42972673d6c/LICENSE-MIT) is byte-identical to the integration notice. The public reference tree is not asserted to be the exact PyPI 0.5.0 sdist. SimKivo's reviewed `uv.lock` pins `meshnavo==0.5.0` from PyPI, including sdist SHA-256 `388a97fb525824fb4e000d6788976c1a0abb77974c2304a32504ffb47b950cc0`; the archived release binaries were not independently unpacked or hashed in this review.

## 3. Source comparison

The full file contents at the above refs were retrieved and compared. Normalize each file by trimming each line, collapsing whitespace runs to one space, and dropping empty and full-line-comment lines. Compute the longest common subsequence (LCS; order retained, not necessarily contiguous), and report `100 × 2 × LCS / (n + m)`. This is a reproducible textual screen, not a semantic similarity measure, a plagiarism probability or proof of independent development.

| Compared files | Normalized lines (PR / comparator) | LCS | Similarity | Longest contiguous matching run (normalized lines) |
|---|---:|---:|---:|---:|
| PR STEP shell / historical STEP shell | 322 / 311 | 278 | 87.84% | 110 |
| PR STEP shell / [base Gmsh wrapper](https://github.com/hirtanak/simkivo/blob/05ecc7920c51aa7b2473bf55a064096f9ed7e1fd/packages/simkivo-model/src/simkivo_model/mesh.py) | 322 / 68 | 5 | 2.56% | 2 |
| PR STEP shell / base crash-box model | 322 / 87 | 2 | 0.98% | 1 |
| PR STEP shell / base OpenCourant deck writer | 322 / 164 | 2 | 0.82% | 1 |
| PR tests / historical tests | 111 / 121 | 5 | 4.31% | 1 |

Base comparator blobs: `mesh.py` `e1f7c116b53c2227cdfb74bb1906a3d3d54b1bb1`; `products/crashbox.py` `6efba50a43094af4abcedfcad5b575f022cc9c7e`; `opencourant_deck.py` `a493da843a8d3a99d22d17c2c75d93df5dd42347`. All are from the reviewed base commit, not moving branch heads.

- The STEP-shell adapter is substantially derived from the historical MeshNavo integration. The primary behavior change is selection of a common dyadic refinement depth by nearest **mean** element edge length rather than an upper bound on longest edge, and a 500,000-triangle pre-recombination budget.
- The legacy geometry/rejection tests were adapted from unittest to pytest, with changed or new cases for mean-edge sizing, installation and CLI. Despite low line-LCS after restructuring, rotated shells, unit conversion, curved surfaces/holes, corruption rejection and packed/wide edge keys are recognizable shared test concepts. The tests therefore retain attribution, not a claim of independent authorship.
- Gmsh wrapper and MeshNavo adapter share the functional objective (STEP shell to conformal shell nodes and connectivity) and common CAD concepts but not the meshing method: the wrapper invokes Gmsh OCC import, duplicate removal, frontal-Delaunay for quads and Blossom recombination; the adapter reads a topological shell via CadQuery/OCP, projects planar faces to local XY, calls MeshNavo polygon generation (ear clipping, uniform midpoint subdivision and greedy convex-quad scoring), welds CAD-topology-identical edges and validates incidence/area/orientation. Both feed the same `ShellMesh` contract. The short textual matches in the base SimKivo comparators are ordinary Python constructs, not evidence of copied Gmsh implementation.
- The prior integration record identified SimKivo's model, Gmsh wrapper and deck code as reference material. Their use/interface and the matched-line scope were evaluated here; no substantive duplication of those comparator files was found by this screen. The upstream Gmsh C++ source tree and other third-party source trees were **not** exhaustively scanned, and unavailable historical browsing records cannot be reconstructed. This assessment does not certify a clean-room implementation, exclude every possible nonliteral similarity or clear any unrelated third-party material.

## 4. License and packaging decision

| Material | Applicable license / action |
|---|---|
| SimKivo project and `simkivo-model` package | GPL-3.0-only retained; no relicensing of the whole project. |
| MeshNavo public package/core | MIT OR Apache-2.0 retained upstream; used as a separately installed dependency. |
| Transferred `step_shell.py` and `test_step_shell.py` in SimKivo | MIT selected; SPDX headers made consistent with that selection; `Copyright (c) 2026 hirtanak` retained. |
| MIT notice | `packages/simkivo-model/LICENSES/MeshNavo-MIT.txt` verified identical to both upstream MIT notices (same blob and content); `pyproject.toml` specifies `license-files = ["LICENSE", "LICENSES/*"]`. No separate Apache notice is required for these two MIT-selected copies. |
| Gmsh | Existing dependency, GPL-2.0-or-later with upstream exceptions; unchanged. No authorization to relicense Gmsh code is claimed. Other third-party licenses, notices and distribution obligations remain in force. |

MIT permits incorporation into a GPLv3 project provided the MIT copyright/permission notice is preserved and the combined work is distributed consistently with GPLv3. This is a scoped integration decision, not a comprehensive SBOM/third-party distribution audit. Verify that the MIT license file is actually present in any built wheel/sdist before release; the packaging declaration was inspected, but distribution archives were not rebuilt here.

References (checked 2026-12-31):
- [OSI: MIT license](https://opensource.org/license/mit)
- [GNU: GPLv3 compatibility guide](https://www.gnu.org/licenses/quick-guide-gplv3.pdf)
- [Gmsh official licensing](https://gmsh.info/#Licensing)
- [MeshNavo public package metadata](https://github.com/hirtanak/MeshNavo/blob/664ff8a25018448ac7f572fa53baa42972673d6c/bindings/python/pyproject.toml)

## 5. Engineering review and release gates

- GitHub CI on the reviewed implementation: [run 52902644568](https://github.com/hirtanak/simkivo/actions/runs/52902644568), dependency audit, dashboard and Python lint/tests all succeeded; the Python job installed the optional group and required the MeshNavo tests. The notice-only amendment needs its own CI result.
- Gmsh remains the default; MeshNavo is optional, not a generic STEP or Gmsh drop-in replacement. It rejects curved/holed/disconnected or invalid shells. It still imports/requires Gmsh in the present architecture.
- PR-reported element counts and minimum edges differ materially, particularly near beads. OpenCourant was not run for the exact reviewed mean-edge implementation. Before production adoption, run at least plain and single-bead cases on both backends (four smoke runs); compare completion, Starter/Engine diagnostics, actual stable time step, wall/core time, element counts, quality and energy/force/crush KPIs. Historical identical-grid comparisons or successful older solver runs are not evidence of equal results for the new meshes.
- Cache migration is independent of this rights decision. Historical entries lacking a version are treated as current installed versions by `cache-rekey`; do not bulk rekey unless original mesher/build provenance has been verified. Back up the cache, exclude or rerun unverifiable entries, and preserve the old benchmark baseline. Never infer an unknown historical Gmsh version from today's installation.
- Follow up separately on extreme short-edge/aspect-ratio behavior, local sizing, Gmsh import decoupling, and tests without the optional dependency; keep Gmsh as the default.

## 6. Planned next-release licensing alignment (separate change)

*Done in 0.9.0: see [licensing-0.9.0.md](licensing-0.9.0.md). The text below is the plan as recorded for PR #64.*

On 2026-12-31 the owner also stated the intention to align SimKivo licensing with MeshNavo in the next release, i.e. **MIT OR Apache-2.0** for eligible owner-controlled code. This is a forward-looking plan, not a change to the license of PR #64, a blanket relicensing of dependencies, or a declaration that a permissive-only combined Gmsh distribution is compliant.

- Inventory all SimKivo packages/files, contributors, imported code, generated assets, dependency/license notices and source/build artifacts. Confirm rights for each artifact; preserve pre-existing third-party notices and previously granted GPL licenses for earlier releases.
- Make MeshNavo the candidate permissive mesher path and isolate the Gmsh-dependent path before issuing a permissive-only release. At present `gmsh` is a required project dependency and `mesh.py` / `cli.py` load its Python API; even selecting MeshNavo does not eliminate that dependency. Assess the relationship and distribution terms of the combined program with qualified OSS-license review. A separately installed/independent Gmsh tool with standard file exchange, or a separately GPL-compatible adapter/distribution, is a possible design; a subprocess or optional extra alone does not prove that the combined work is legally separate. Another option is an appropriate commercial license from the Gmsh rights holder.
- Verify that the permissive distribution installs and runs with no Gmsh package, import, or bundled native library, or otherwise provide a documented license-compatible basis for any Gmsh combination. Also check all other relevant dependencies and solver integrations; this audit did not clear them.
- In a separate release PR, update eligible source SPDX notices, root and package license metadata, both full license texts, documentation, distribution notices/SBOM, and CI/package checks. Test both independent backends and verify actual packaged artifacts. Do not silently remove prior third-party notices or claim existing downstream GPL releases were retroactively revoked.

次期リリースでのライセンス統一は別 PR とする。今回は GPL-3.0-only の SimKivo へ MIT のコードを取り込む監査のみを完了させる。移行時は Gmsh との直接依存・配布形態、その他の第三者著作物、全パッケージの権利範囲を確認してから変更する。

**Merge recommendation:** rights/provenance item for the two files is addressed. Integrate as an opt-in, explicitly limited backend only after the maintainer confirms fresh CI and the solver gate or explicitly records acceptance of experimental-only status. This does not approve other integrations, certify numerical equivalence or authorize a production cache migration.
