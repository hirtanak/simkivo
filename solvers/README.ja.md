# solvers

[English](README.md)

ジョブスクリプトから呼び出すソルバーの実行ラッパー。ジョブは `$SIMKIVO_SOLVERS`（クラスタ設定の `solvers_root`、既定は `/opt/solvers`。開発用クラスタはこのディレクトリを読み取り専用でマウント）から呼び出す。

| 分野 | ソルバー | 版 | ライセンス | 入手元 |
|---|---|---|---|---|
| Crash（陽解法） | **OpenCourant**（OpenRadioss のコミュニティ継続版） | `latest-20261011`（commit `cb760c2`） | AGPL-3.0 | GitHub Releases（`OpenCourant_linux64.zip` / `linuxa64.zip`、sha256 で検証） |
| CFD | **OpenFOAM**（openfoam.com） | v2606 | GPL-3.0 | apt `openfoam2606-default`（dl.openfoam.com, jammy arm64/amd64） |
| CFD の形状最適化 | **SU2**。`SU2_CFD_AD`（離散随伴）、`SU2_DEF`、`SU2_DOT_AD`、`shape_optimization.py` と専用の Open MPI 5 を含む | 8.5.0 | LGPL-2.1 | conda-forge。`su2/install.sh` が micromamba `2.10.0-0`（sha256 で検証）で入れる |
| 構造（トラスの寸法最適化） | **CalculiX** `ccx`。製品 `truss_sizing` の最適化に使う Python 3.12、numpy、scipy を同梱 | 2.24 | GPL-2.0-or-later | conda-forge。`calculix/install.sh` が micromamba `2.10.0-0`（sha256 で検証）で入れる |

## OpenRadioss について（2026-12 時点）

- 公式の OpenRadioss は 2026-09-25 のコミット `bad66886` を最後に終了した。`openradioss.org` は Siemens Simcenter Radioss へリダイレクトされ、GitHub の公式リポジトリも削除されている。
- **OpenCourant** は 2026-10-02 に始まったコミュニティによる継続版。公式の最終コミットを祖先に持ち、`behind_by: 0`（公式の履歴を欠かさず引き継いでいる）ことを GitHub の compare API で確認した。入力形式とツール名は OpenRadioss と同じ（starter/engine、`anim_to_vtk`、`th_to_csv`）。
- 実行ファイルは RHEL8 / GCC 8.5 でビルドされている。**Ubuntu 24.04 の OpenMPI 4.1.6 では MPI 版の engine がセグメンテーション違反を起こす**（シリアル版は正常）。Ubuntu 22.04 の OpenMPI 4.1.2 と、Rocky Linux 9 標準の OpenMPI 4.1.1（x86_64、TRITUBV4 を 1 ノード 8 ランクと 2 ノード 16 ランクで確認）では正常に動く。dev-cluster は両方とも 22.04 にそろえた。実クラスタでも、OpenMPI 4.1.x と古い gfortran の組み合わせを使うこと。

## 実クラスタへの配置

ジョブスクリプトはソルバーを `$SIMKIVO_SOLVERS`（クラスタ設定の `solvers_root`、既定は `/opt/solvers`）から呼び出す。

```bash
simkivo deploy-solvers onprem-hpc                 # openfoam/ と opencourant/ のラッパーを solvers_root にコピー
simkivo deploy-solvers onprem-hpc --opencourant   # さらに OpenCourant をクラスタ上でダウンロードして展開
simkivo deploy-solvers onprem-hpc --calculix      # さらに CalculiX と Python を入れる（conda-forge、約 400 MB、root 不要）
simkivo deploy-solvers onprem-hpc --su2           # さらに SU2 と Open MPI を入れる（conda-forge、約 700 MB、root 不要）
simkivo check onprem-hpc                          # 接続・スケジューラ・キュー・作業領域・ソルバー・MPI を診断
```

- `opencourant/install.sh` は CPU アーキテクチャ（x86_64 / aarch64）に合う公式リリースを取得し、GitHub が公開している sha256 で検証する。計算ノードがインターネットに出られないことが多いので、ログインノードで実行する。
- `calculix/install.sh` は、`$SIMKIVO_SOLVERS/dist/calculix-2.24` に自己完結した conda 環境（ccx、python、numpy、scipy）を作る。Kubernetes のジョブは共有ボリュームから使うので、ソルバーのイメージに追加は要らない。
- `SIMKIVO_MPIRUN_FLAGS`：未設定なら `--oversubscribe`（開発用コンテナ向け）。実クラスタでは `""` にする（`clusters.yaml` の `env`）。
- OpenFOAM の場所は `OPENFOAM_ROOT`（既定 `/usr/lib/openfoam/openfoam2606`）。

## 取得と実行

```bash
solvers/opencourant/fetch_samples.sh                     # TRITUBV4, BOX1BL（QA 衝突モデル）
# OpenCourant 本体（solvers/dist/ は git 管理外。x86_64 のホストでは OpenCourant_linux64.zip、sha256 は 6cb41967…8ec94）
mkdir -p solvers/dist/opencourant-20261011 && cd $_ && \
  curl -LO https://github.com/OpenCourant/OpenCourant/releases/download/latest-20261011/OpenCourant_linuxa64.zip && \
  echo "ded9814e2460767353d591c89695ba1f76251291041943ab0ad73070a6c865f7  OpenCourant_linuxa64.zip" | shasum -a 256 -c && \
  unzip -q OpenCourant_linuxa64.zip

simkivo submit dev-slurm --name tritubv4 --ntasks 4 --inputs solvers/samples/opencourant/tritubv4 --wait -- \
  '$SIMKIVO_SOLVERS/opencourant/run.sh TRITUBV4_0000.rad'
simkivo submit dev-pbs --name motorbike --ntasks 4 --wait -- \
  '$SIMKIVO_SOLVERS/openfoam/run_motorbike.sh "$SIMKIVO_NPROCS" 100'
```

`run.sh` は starter → engine（MPI）→ `anim_to_vtk`（`*.gz` 出力にも対応）→ `th_to_csv` の順に実行する。

## 検証結果

| ケース | クラスタ | 結果 |
|---|---|---|
| TRITUBV4（三角形シェルのチューブ圧壊、4 MPI） | Slurm / PBS | リファレンスと完全一致：2570 サイクル、t=0.07483、IE=1.996E+04、KE=4.799E+05。VTK 16 フレームと TH の CSV を出力 |
| motorBike（snappyHexMesh + simpleFoam、4 MPI、100 反復） | Slurm / PBS | 354,551 セル、約 66 秒（simpleFoam 25 秒）、両クラスタで同じ値 Cd=0.4125 / Cl=0.0753（100 反復時点、未収束） |

## motorBike サンプル（2026-12-02 追加）

| スクリプト | 内容 | 規模 |
|---|---|---|
| `openfoam/run_motorbike_les.sh` | 物理時間 10 秒の DDES（`pisoFoam/LES/motorBike` が元。pimpleFoam、Courant 数に応じた可変時間刻み、0.5 秒ごとのチェックポイントから再開可能）。断面・車体・渦の等値面をアニメーション用に出力し、2 秒以降を時間平均する | 約 81 万セル、8 並列、最大 Courant 数 1.5 で 6.5 時間（52,024 ステップ）。出力は約 1 GB。ジョブの制限時間は 24 時間で投入する（クラスタの既定 30 分では打ち切られる） |
| `openfoam/run_motorbike_splash.sh` | motorBike に水をかける（`interFoam/RAS/motorBike` が元。VOF、界面に合わせた動的細分化）。水面を 0.02 秒ごとに等値面として出力し、バイク全体とライダーにかかる力を記録する。水の塊の位置・格子細分化の上限は環境変数で変えられる | 3〜7 万セル（動的）、5 並列で物理時間 2 秒が 24 分。**分割は x 方向の hierarchical（チュートリアルと同じ）にすること**。scotch・8 並列では t=0.41 s で発散した |
| `openfoam/run_case.sh` | simkivo-model が書いた自己完結のケースを実行する（ケースの `Allrun` を OpenFOAM の RunFunctions とともに読み込む。`NP` = ランク数）。LLM ベンチの製品が使う | 数秒〜約 2 分 |
| `openfoam/run_external_aero.sh` + `obj_merge.py` | チュートリアルのバイクから部品を差し替えて定常計算する（`AERO_BASE=motorbike-tutorial`）。部品ごとの力（`AERO_PART_FORCES`）と、部品ごとの細分化レベル（`AERO_REGION_LEVELS`）を指定できる | 約 36 万セル、4 並列で 3〜5 分 |

**注意**：OpenFOAM のチュートリアルの controlDict は、関数オブジェクトを直接書いている場合がある。`system/forceCoeffs` などの別ファイルを書き換えても**反映されない**。必ず `foamDictionary -entry functions/<name>/...` で controlDict 側を変更し、反映されたか確認すること（Ahmed の Cd を誤った原因）。

## サンプルモデルのライセンス

`samples/opencourant/*` は SISW Siemens Industry Software Inc. の著作物で、**CC BY-NC 4.0（非商用利用のみ）**。

## 実行スクリプトのライセンス

`openfoam/` は GPL-3.0-only です（[LICENSE](openfoam/LICENSE)）。`openfoam/les/` と motorBike のスクリプトは、OpenFOAM のチュートリアルを元にしています。ほかの実行スクリプトは、Simkivo のほかの部分と同じ MIT OR Apache-2.0 です。
