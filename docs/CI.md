# CI/CD

[日本語は下にあります / Japanese below](#cicd-日本語)

| Workflow | When | What |
|---|---|---|
| [`ci.yml`](../.github/workflows/ci.yml) | Every push to `main`, every pull request, manual | **python**: Ubuntu 24.04, Python from `.python-version` (3.12), exact versions from `uv.lock` (`uv sync --locked --group gmsh`; Rust 1.100.1 builds MeshNavo from its source distribution, because there is no x86_64 wheel), `ruff check`, `pytest` with both meshers. **python-default**: the installation as released (`uv sync --locked`), with no Gmsh and none of its system libraries: all tests, start and restart of the API. **packages**: builds the wheels and source distributions, checks their licenses and dependencies (`scripts/check_dist.py`) and installs them as documented, without a mesher and with Gmsh (`scripts/check_wheel_install.sh`). **python-without-meshnavo**: Gmsh only, and the tests of the model package, the result cache and AutoSim. **dashboard**: Node 22, `npm ci`, `tsc --noEmit`, `npm run build`, then the Playwright end-to-end tests (`apps/dashboard/e2e`, Chromium, the API mocked in the browser). **audit**: `pip-audit` and `npm audit` |
| [`release.yml`](../.github/workflows/release.yml) | Push of a tag `vX.Y.Z`; manual, without publishing | Checks that the tag matches every package version and that `CHANGELOG.md` has a section for it, builds the Python wheels and source distributions, checks their licenses, installs the packages to be released, adds the dependency lists (SBOM), then creates the GitHub Release with them (release notes taken from `CHANGELOG.md`). **The release also needs all of `ci.yml`, all tests with Gmsh installed and the integration test to pass**, although Gmsh itself is not released. The release job then waits for approval in the `release` environment |
| [`integration.yml`](../.github/workflows/integration.yml) | Mondays 03:17 UTC, manual, every release | Builds the Docker dev clusters, installs OpenCourant, runs `simkivo check` and one crash box (Slurm) plus one short OpenFOAM motorBike job (PBS), and solves cases meshed with Gmsh (`infra/dev-cluster/check_gmsh.py`: crash box against MeshNavo, cylinder against its reference); then, without Gmsh, a study through the API on both (`check_api_study.py`). In a second job the same on Kubernetes (kind), without Gmsh. In a third, MeshNavo is compared with Gmsh on eighteen crash boxes (`scripts/qualify_meshnavo.py`; the report, decks and histories are in the artifact `qualification`). 10 to 20 min. **Run it by hand on the release candidate before the tag**: Actions > Integration > Run workflow |
| [`dependabot.yml`](../.github/dependabot.yml) | Weekly (Docker monthly) | Update pull requests for uv, npm, GitHub Actions and the dev-cluster base images |

Design rules:

- No secrets are needed. Workflows get a read-only token; only the release job may write (to create the release).
- Every action is pinned to a full commit SHA (the version is in a comment). Dependabot proposes updates.
- Python is pinned to 3.12 by `.python-version`. Without it, uv picks the newest Python, which some dependencies (VTK) do not support yet.
- Gmsh and VTK need these system libraries on Ubuntu: `libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1 libxext6 libgomp1`.

## Run the same checks locally

```bash
uv sync --locked && uv run ruff check . && uv run pytest -q
(cd apps/dashboard && npm ci && npx tsc --noEmit && npm run build)
# end-to-end tests; PW_CHANNEL=chrome uses an installed Chrome instead of `npx playwright install chromium`
(cd apps/dashboard && PW_CHANNEL=chrome npm run e2e)
```

## Making a release

1. Set the same version in every `pyproject.toml` and `apps/dashboard/package.json`, and add a `## X.Y.Z` section to `CHANGELOG.md`.
2. Commit, merge, then try the release: Actions > Release > **Run workflow** on `main`. It does everything except publishing: the packages, SBOM and checksums (artifact `dist`), an upgrade of the 0.8.0 packages in place and back (`scripts/check_upgrade.sh`), all tests, those with Gmsh, and the integration test.
3. When it has passed, tag that commit: `git tag vX.Y.Z && git push origin vX.Y.Z`.
4. Approve the `release` deployment in the Actions tab.

## Repository settings (once)

| Where | Setting |
|---|---|
| Settings → Actions → General | Workflow permissions: **Read repository contents**. Do not allow Actions to create or approve pull requests. Fork pull request workflows (once public): **Require approval for first-time contributors** |
| Settings → Environments | Create `release`, add yourself as **required reviewer**, deployment branches and tags: `v*` |
| Settings → Rules → Rulesets | Ruleset for `main`: block force pushes and deletion, **require status checks** `Python (lint + tests)`, `Dashboard (types + build)`. Pull requests optional while working alone (allow yourself to bypass) |
| Settings → Advanced Security | Dependabot alerts and security updates: **on**. After making the repository public: CodeQL default setup, secret scanning with push protection, private vulnerability reporting: **on** |

Plan limits: on the GitHub Free plan, environment protection rules (required reviewers) and rulesets / branch protection are **not enforced on private repositories**. They work for free once the repository is public (or on GitHub Pro). Until then, only people with write access can push tags, so only they can trigger a release.

Minutes: on a private repository the Free plan includes 2,000 Linux minutes per month (CI uses about 5 to 8 per run, the integration test about 10). Public repositories use standard runners for free.

---

# CI/CD（日本語）

| ワークフロー | 実行のタイミング | 内容 |
|---|---|---|
| [`ci.yml`](../.github/workflows/ci.yml) | `main` への push、すべての Pull Request、手動 | **python**：Ubuntu 24.04、Python は `.python-version`（3.12）、依存は `uv.lock` どおり（`uv sync --locked --group gmsh`。MeshNavo は x86_64 の wheel がないため、Rust 1.100.1 でソースからビルドする）、`ruff check`、両方のメッシャーを入れた `pytest`。**python-default**：配布と同じ構成（`uv sync --locked`。Gmsh もそのシステムライブラリもない）で、全テスト、API の起動と再起動。**packages**：wheel とソース配布物を作り、ライセンスと依存を検査し（`scripts/check_dist.py`）、文書どおりの導入、メッシャーなし、Gmsh ありの 3 通りで確かめる（`scripts/check_wheel_install.sh`）。**python-without-meshnavo**：Gmsh だけを入れた環境で、モデルのパッケージ、結果キャッシュ、AutoSim のテストを実行する。**dashboard**：Node 22、`npm ci`、`tsc --noEmit`、`npm run build`、続いて Playwright の E2E テスト（`apps/dashboard/e2e`、Chromium、API はブラウザ内でモック）。**audit**：`pip-audit` と `npm audit` |
| [`release.yml`](../.github/workflows/release.yml) | タグ `vX.Y.Z` の push。手動実行もでき、その場合は公開しない | タグとすべてのパッケージのバージョンが一致すること、`CHANGELOG.md` にその版の節があることを確認し、Python の wheel と sdist を作ってライセンスを検査し、公開する配布物を実際に導入し、依存の一覧（SBOM）を加えて GitHub Release を作成（リリースノートは `CHANGELOG.md` から）。**Gmsh 自体は配布しないが、`ci.yml` の全ジョブ、Gmsh を入れた全テスト、統合テストに合格しなければリリースできない。** そのあと、Release を作るジョブは `release` 環境での承認を待つ |
| [`integration.yml`](../.github/workflows/integration.yml) | 毎週月曜 03:17 UTC、手動、リリースのたび | Docker の開発用クラスタを作り、OpenCourant を導入し、`simkivo check`、クラッシュボックス 1 件（Slurm）、短い OpenFOAM の motorBike 1 件（PBS）を流し、Gmsh でメッシュを作ったケースも解く（`infra/dev-cluster/check_gmsh.py`：クラッシュボックスは MeshNavo と、円柱は参照解と比べる）。続けて、Gmsh のない環境で、API からのスタディを両方のクラスタで行う（`check_api_study.py`）。2 つ目のジョブで、同じことを Gmsh なしで Kubernetes（kind）でも行う。3 つ目のジョブで、クラッシュボックス 18 設計について MeshNavo を Gmsh と比べる（`scripts/qualify_meshnavo.py`。レポート、入力、時刻歴は成果物 `qualification`）。10〜20 分。**タグを付ける前に、リリース候補に対して手動で実行する**：Actions > Integration > Run workflow |
| [`dependabot.yml`](../.github/dependabot.yml) | 毎週（Docker は毎月） | uv・npm・GitHub Actions・開発用クラスタのベースイメージの更新 PR |

方針：

- 秘密情報（Secrets）は不要。ワークフローのトークンは読み取り専用で、書き込みは Release を作るジョブだけ。
- 各 Action はコミット ID で固定（バージョンはコメントに記載）。更新は Dependabot が提案する。
- Python は `.python-version` で 3.12 に固定。無いと uv が最新の Python を選び、一部の依存（VTK）が対応していない。
- Ubuntu では Gmsh と VTK に次のシステムライブラリが必要：`libglu1-mesa libgl1 libxrender1 libxcursor1 libxft2 libxinerama1 libxext6 libgomp1`。

## 手元で同じ確認をする

```bash
uv sync --locked && uv run ruff check . && uv run pytest -q
(cd apps/dashboard && npm ci && npx tsc --noEmit && npm run build)
# E2E テスト。PW_CHANNEL=chrome でインストール済みの Chrome を使う（`npx playwright install chromium` の代わり）
(cd apps/dashboard && PW_CHANNEL=chrome npm run e2e)
```

## リリースの手順

1. すべての `pyproject.toml` と `apps/dashboard/package.json` を同じバージョンにし、`CHANGELOG.md` に `## X.Y.Z` の節を追加する。
2. コミットしてマージし、リリースを試す：Actions > Release > **Run workflow** を `main` で実行する。公開以外のすべて、つまり配布物、SBOM、チェックサム（artifact `dist`）、0.8.0 の配布物からの更新と復元（`scripts/check_upgrade.sh`）、全テスト、Gmsh を入れたテスト、統合テストを行う。
3. 合格したら、そのコミットにタグを付ける：`git tag vX.Y.Z && git push origin vX.Y.Z`。
4. Actions タブで `release` のデプロイを承認する。

## リポジトリの設定（最初に一度）

| 場所 | 設定 |
|---|---|
| Settings → Actions → General | Workflow permissions は **Read repository contents**。Actions に PR の作成・承認を許可しない。Public 化後のフォークからの PR は **Require approval for first-time contributors** |
| Settings → Environments | `release` を作り、自分を **Required reviewers** に追加。対象のブランチ・タグは `v*` |
| Settings → Rules → Rulesets | `main` 用：強制 push と削除を禁止、ステータスチェック `Python (lint + tests)` と `Dashboard (types + build)` の成功を**必須**。一人で開発している間は PR を必須にせず、自分は例外（bypass）にしてよい |
| Settings → Advanced Security | Dependabot alerts と security updates を**有効**。Public 化後に CodeQL（default setup）、Secret scanning と push protection、Private vulnerability reporting を**有効** |

プランによる制限：GitHub の無料プランでは、Private のリポジトリでは Environment の承認ルール（Required reviewers）と Ruleset・ブランチ保護が**適用されない**。Public にすれば（または GitHub Pro なら）無料で使える。それまでは、タグを push できる（＝リリースを起動できる）のは書き込み権限のある人だけ。

実行時間：Private のリポジトリでは無料プランで Linux 月 2,000 分（CI は 1 回 5〜8 分、結合テストは約 10 分）。Public なら標準の実行環境は無料。
