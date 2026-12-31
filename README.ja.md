<p align="center"><img src="docs/assets/simkivo-icon.png" width="96" height="96" alt="Simkivo"></p>

# Simkivo（シムキボ）

[English](README.md) · [![CI](https://github.com/hirtanak/simkivo/actions/workflows/ci.yml/badge.svg)](https://github.com/hirtanak/simkivo/actions/workflows/ci.yml)

[![Simkivo の紹介動画（60 秒）— クリックで再生](docs/assets/simkivo-overview-poster.jpg)](docs/assets/simkivo-overview.mp4?raw=true)

▶ **[紹介動画（60 秒、MP4）](docs/assets/simkivo-overview.mp4?raw=true)**：Dashboard の各ページ、統合しているソルバー、ログインから結果確認までの流れ。

▶ **[v0.5.0 の新機能：サロゲートモデル（60 秒、MP4）](docs/assets/simkivo-surrogates-v0.5.mp4?raw=true)**：ランから KPI を学習、精度の判断、2 万件のスクリーニング、選んだ案をソルバーで確認。GTX 1070 での学習と次の版の予定（日本語の字幕付き）。

▶ **[v0.1.0 から v0.4.0 までの新機能（30 秒、MP4）](docs/assets/simkivo-updates-v0.4.mp4?raw=true)**：設計スタディ、Azure CycleCloud、ベイズ最適化とジョブ配列、シングルサインオンと共有、LLM ベンチ（日本語の字幕付き）。

**Simkivo** は HPC シミュレーションの統合プラットフォームです。バージョンは **0.9.0** です。次のことができます。

- 製品のパラメータから、CAD・メッシュ・ソルバーのケースを作る（クラッシュは OpenCourant、CFD は OpenFOAM）
- SSH 経由で Slurm / PBS / Kubernetes クラスタに投入して計算する（社内、Azure CycleCloud、AWS ParallelCluster）
- KPI・グラフ・3D 結果を Web の Dashboard で見る

設計スタディは、より良い設計を探す過程をひとまとめにします。ランのまとまりである試行（DOE、手で選んだ案、上位案の周りへの絞り込み、ベイズ最適化による提案、数千件の設計をミリ秒で予測するサロゲートモデルで選んだ案）をジョブ配列で投入し、パレート図と予算を持ち、同僚と共有できます。Dashboard の Chat では、ローカル（Ollama）、Claude API、OpenAI API の LLM アシスタントが設計変更を提案し、ランや試行を投入し（実行前にユーザーの承認を得ます）、結果を比較します。LLM ベンチでは、各モデルがそれをどこまでできるかを参照解に照らして測ります（[最初の結果](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark)）。

| 分野 | 内容 |
|---|---|
| 製品 | JSON Schema のフォームで扱うパラメトリックモデル：クラッシュボックス、Ahmed body、motorBike のウインドスクリーン、motorBike の非定常計算、水かけ。参照解付きの検証用製品（片持ち梁、平行平板の流れ、DFG の円柱）と最適化のベンチマーク（梁の断面、10 本・25 本トラス、RAE 2822 翼型） |
| CAD・メッシュ | CadQuery、Gmsh、snappyHexMesh。クラッシュボックスでは任意で MeshNavo も使える |
| ソルバー | OpenCourant（OpenRadioss のコミュニティ継続版）、OpenFOAM v2606。任意で CalculiX 2.24 と SU2 8.5.0 |
| クラスタ | SSH 経由の Slurm / PBS / Kubernetes、接続診断、ソルバーの配置、クラウドの起動・停止、アイドル時の自動停止、コア時間と費用の表示 |
| ターミナル | Azure CycleCloud のクラスタへのブラウザの SSH ターミナル（スケジューラノード、ランのジョブディレクトリや計算ノード）を別タブで開く。ログインごとに有効化し、すべてのセッションを記録。本人の Linux アカウント（新しい Azure のクラスタでは既定）か、クラスタの共有アカウントで開く |
| クラウド | Azure CycleCloud のサーバーと Slurm / OpenPBS クラスタを Dashboard から作成：読み取りだけの事前チェック、承認する料金付きのプラン、専用のリソースグループ、AMD 優先の VM サイズ、Spot の計算ノード、Slurm / OpenPBS クラスタを単独でもサーバーと一緒にも作成。停止してもスケジューラのディスクは次の起動まで残し、削除で消す |
| Dashboard | 状態が即時に反映されるラン一覧、進捗のライブ表示・グラフ・3D アニメーション付きの詳細、比較、失敗したランの再投入と再開、Chat（会話を一覧から削除できる） |
| API と MCP | スクリプトや CI 向けの個人の API トークン（read / write / admin の scope、有効期限、回数制限）。`/api/mcp` の MCP サーバーで、AI アシスタント（Claude Code、Claude Desktop など）がランやスタディを読み、ランを提案できる（ダッシュボードで承認するまで実行しない）。`/api/docs` に OpenAPI |
| 運用 | 種類ごとの JSON Lines のログ（アプリ、アクセス、LLM、クラウド、監査）。要求 ID 付きで、秘密情報はマスク。Vector か syslog で VictoriaLogs に送れる（切り替え式、各記録は 1 回だけ、backfill 付き）。監査ログの画面、ユーザー・モデル別の LLM の使用量、`/api/healthz` と `/api/readyz`、DB の定期バックアップ、`simkivo-api doctor` |
| スタディ | 試行スレッド（DOE、手で選んだ案、上位案の周りへの絞り込み、予測値付きのベイズ最適化による提案）、サロゲートモデル（ガウス過程またはニューラルネットのアンサンブル。GPU ホストでの学習も可。交差検証の精度、What if、2 万件のスクリーニング、予測と計算の比較）、表面の場のサロゲート（まだ計算していない設計の全面の圧力。POD + GP か GPU ホストで学習するニューラルな場。3D 表示と表面のグループごとの抗力）、試行のジョブ配列での投入、向きの異なる目的にも対応したパレート図、スタディごとの予算（費用とラン数）、スタディごとの会話 |
| ユーザー | シングルサインオン（OpenID Connect）またはローカルのパスワード、管理者、ユーザーやグループへのスタディの共有（閲覧・編集）、会話の読み取り専用の共有 |
| LLM | Ollama（ローカルモデル）、Claude API、OpenAI API。オフライン／オンライン／ハイブリッドのモードで分ける（既定はオフライン）。スキーマ検証と承認ゲート付きのツール呼び出し |
| LLM ベンチ | 会話で受けた CAE の依頼を LLM が検証済みの結果まで運べるか：台本の会話（日本語・英語）、参照解とランに照らした 6 軸の判定、予算と見積もり付きの再開できる実行、英語版と日本語版のレポート（HTML・PDF） |

## 文書

| 文書 | 内容 |
|---|---|
| [docs/SETUP.ja.md](docs/SETUP.ja.md) | 構成図、必要なリソース、ポート、アドレスとアクセスの設定、認証、ゼロからのインストール |
| [docs/SAMPLES.ja.md](docs/SAMPLES.ja.md) | サンプルケース、参考結果、再現手順 |
| [docs/BENCH.ja.md](docs/BENCH.ja.md) | LLM ベンチ：仕組み、判定、コマンド、ケースの追加 |
| [docs/MCP.ja.md](docs/MCP.ja.md) | API トークンと MCP サーバー：scope、クライアントの接続、ツール、承認 |
| [docs/OPERATIONS.ja.md](docs/OPERATIONS.ja.md) | ログ、VictoriaLogs への送信（Vector、syslog）、監査ログ、ヘルスチェック、バックアップ、`simkivo-api doctor` |
| [docs/AUTOSIM.ja.md](docs/AUTOSIM.ja.md) | study の時刻歴の AutoSim 向けエクスポートと、時刻歴モデルの共通の採点 |
| [SECURITY.md](SECURITY.md) | セキュリティの考え方と脆弱性の報告方法 |
| [CHANGELOG.md](CHANGELOG.md) | リリースノート |
| [docs/CI.md](docs/CI.md) | CI/CD のワークフロー、リリース手順、リポジトリの設定 |

## ディレクトリ構成

| ディレクトリ | 内容 |
|---|---|
| [`packages/simkivo-scheduler`](packages/simkivo-scheduler) | Slurm / PBS / Kubernetes アダプタ、SSH 接続、クラウドプロバイダ、クラスタ診断、CLI `simkivo` |
| [`packages/simkivo-cloud`](packages/simkivo-cloud) | クラウドのプロビジョナ（Azure CycleCloud）：サーバーとクラスタの作成・削除、料金付きのプラン |
| [`packages/simkivo-llm`](packages/simkivo-llm) | LLM プロバイダ（Ollama、Claude API、OpenAI API）、ツール呼び出しのループ |
| [`packages/simkivo-bench`](packages/simkivo-bench) | LLM ベンチ：ケースのスイート、ハーネス、判定、レポート、CLI `simkivo-bench` |
| [`packages/simkivo-model`](packages/simkivo-model) | 製品パラメータ → CadQuery → メッシュ → ソルバーのケース、KPI |
| [`packages/simkivo-gmsh`](packages/simkivo-gmsh) | Gmsh によるメッシュ作成。GPL-3.0-only のため別のパッケージにしている |
| [`services/api`](services/api) | FastAPI のバックエンド：ランのライフサイクル、KPI、3D メッシュ、イベント配信、Chat エージェント |
| [`apps/dashboard`](apps/dashboard) | Next.js の Dashboard |
| [`solvers`](solvers) | クラスタで動かすソルバーのラッパー、OpenCourant のインストーラ、サンプルの取得スクリプト |
| [`infra/dev-cluster`](infra/dev-cluster) | 開発用の Slurm / PBS クラスタ（Docker） |
| [`infra/k8s`](infra/k8s) | Kubernetes 用：ジョブのイメージ、アカウントと権限、kind の開発用クラスタ |
| [`infra/web`](infra/web) | LAN 向けの HTTPS とログイン |
| [`infra/macstudio-llm-lan`](infra/macstudio-llm-lan) | Mac で動く Ollama を、許可した LAN のクライアントにだけ公開する補助コマンド |
| [`examples`](examples) | クラスタ設定の例とサンプルのスクリプト |

## クイックスタート（開発用）

```bash
uv sync && uv run pytest
infra/dev-cluster/setup-keys.sh && docker compose -f infra/dev-cluster/compose.yaml up -d --build
(cd apps/dashboard && npm ci && npm run build)
uv run simkivo-api user add USERNAME
scripts/services.sh start                      # https://localhost:8443
```

OpenCourant、TLS、実クラスタを含む完全な手順は [docs/SETUP.ja.md](docs/SETUP.ja.md) を参照してください。

## 現状と既知の制限（v0.9.0）

- **AutoSim の軌道プログラムは、検査はしますが隔離はしていません。** 取り込んだプログラムは、静的な検査と管理者によるコードのレビューを通ったあと、制限時間付きの別プロセスで動きます。そのプロセス自体は、ネットワークとファイルシステムに触れられます。プログラムは、採用基準に合格した設計の群でだけ有効になります。0.7.1 からは、設計の細区分（例：四面すべてのビード）も判定します。クラッシュボックスの 28 案の受入評価で承認し直すと、最初のプログラムが合格するのはビードなしの設計だけでした。四面のビードはピークが 11.8 % 外れ、残る 1 本の設計は少なすぎて判定できず、2 本の設計は不合格です（つぶれ量の最悪 43 % まで）。そのため、ビードのある設計はすべて適用範囲外と表示されます。予測には GP の値も並べて表示します（0.7.1 で入力を揃えるよう修正しました）。時刻歴を持つ製品は、今は `crashbox` だけです。

- **表面の場のサロゲートの予測は推定値で、今は `motorbike_screen` だけが対象です。** Docker の Slurm 開発用クラスタで計算した風防の 80 案の DOE で、ニューラルな場は学習に使わなかったランの Cp を全体 14 %（風防 17 %）、圧力抗力を平均 0.7 % の誤差で再現しました。学習は NVIDIA GTX 1070 で 30 分です。0.6.1 から、場は最後の 200 反復の平均で保存され、ソルバー自身の揺らぎは 5〜7 % から約 1 % に下がりました。平均した場で測り直すと、POD + GP は全体 16 % から 15 %（風防 27 % から 23 %）に下がり、ニューラルな場は約 14 % のままでした。誤差の大部分はモデルとデータ量によるものです。ほかの製品には、表面の場と、変わる部分の CAD が必要です。

- **サロゲートの予測は推定値です。** スタディの KPI のガウス過程とニューラルネットのサロゲートを、Docker の Slurm 開発用クラスタで確認しました（クラッシュボックス：スクリーニングで選んだ 4 案の予測と計算値の差は、吸収エネルギー 0.1 %、ピーク荷重 0.5 %）。ニューラルネットは SSH 先の NVIDIA GTX 1070 のホストで学習できることも確認済みです。学習するのはスカラーの KPI だけで、先に DOE が必要です。精度は交差検証の値が目安なので、選んだ案はソルバーで確かめてください。

- **Azure CycleCloud は新しい機能です。** CycleCloud サーバーと Slurm・OpenPBS クラスタの作成、停止・起動・削除を Azure（japaneast）で確認しました。クラッシュボックスの 8 ランク・2 ノード計算を Slurm（Ubuntu 22.04、Open MPI 4.1.2）と OpenPBS（AlmaLinux 8、HPC-X）で、Ahmed body（OpenFOAM）を Slurm で、ノードイメージからのノード起動も確認済みです。InfiniBand のサイズはまだ確認していません。Dashboard から作れるのは Azure だけです。
- **AWS ParallelCluster は実験的な機能です。** プロバイダ（既存クラスタの起動・停止・状態の取得）は模擬応答に対してだけテストしています。
- **動作を確認した環境。** 同梱の Docker 開発用クラスタ（Slurm 21.08、OpenPBS 23.06、Ubuntu 22.04、OpenFOAM v2606、Open MPI 4.1.2）と、macOS（Apple シリコン）上のサーバーで、投入から結果表示まで確認しました。0.7.2 では、物理サーバーの社内 Slurm クラスタ（Slurm 26.05、Rocky Linux 9、Open MPI 4.1.1、x86_64 の 2 ノード）にも新しい API で接続し、クラッシュボックス（2 ノード 16 並列）と短い Ahmed body の計算が通ることを確認しました。0.7.3 では、同じサーバーの Kubernetes 1.37（kubeadm、containerd、Calico、NFS のボリューム。x86_64 の 1 ノード）でも確認しました。8 ランクのクラッシュボックスは Slurm と同じ KPI になり、短い Ahmed body、4 設計のスタディ（1 つの Indexed Job）、中止、時間切れ、メモリ不足、大きすぎるジョブの扱いも確かめました。0.7.4 では、この Kubernetes の 2 ノードでも確認しました。クラッシュボックス（2 ノード 16 並列）は同じ KPI になり、motorBike は各ノードで 8 ランクずつ動きました。中止、時間切れ、メモリ不足、大きすぎるジョブ、同じノードを待つ複数のランの扱いも確かめました。マネージドの Kubernetes（AKS、EKS）と、物理サーバーの PBS クラスタではまだ試していません。
- **クラウドの LLM は online か hybrid のモードのみ。** Claude と OpenAI のプロバイダは LLM ベンチで実際の API に対して使いました。その場合、会話はサイトの外に出ます（[SECURITY.md](SECURITY.md)）。
- **LLM ベンチはコマンドラインのみ。** ダッシュボードの画面はまだありません。スイートは 3 ケース（構造と流体）で、Docker の開発用クラスタで実施しました。クラスタの大きさを超えるランク数のランは、大きさ（`max_tasks_per_node`、`max_nodes`）を設定したクラスタでは投入前に断ります。設定していない場合は、始められないとスケジューラが報告した時点でキャンセルし、FAILED にします。
- **再開には再実行できるジョブスクリプトが必要。** 止まったジョブを最後のチェックポイントから続けられるのは motorBike の非定常計算（DDES）だけです。他の製品は最初から再投入します。
- **金額の予算には単価が必要。** 費用の上限は `price_per_core_hour` を設定したクラスタにだけ効きます。それ以外ではラン数の上限だけが効きます。
- **信頼できるネットワーク専用。** 社内ネットワークでの利用を前提にしています。インターネットへの直接公開に耐える作りではありません（[SECURITY.md](SECURITY.md) を参照）。
- **クラスタは制限しない限り全員が使えます。** 管理者かクラスタの管理者がメンバーだけに制限できます（Clusters 画面の **Access**）。ラン・スタディ・会話は、スタディ（またはスタディの会話）を共有しない限り所有者だけのものです。ブラウザのターミナルは、全員がクラスタの共有アカウントでログインします。本人のアカウントを使うクラスタ（新しい Azure のクラスタでは既定）は別です（[docs/SETUP.ja.md](docs/SETUP.ja.md)）。
- **シングルサインオンは Keycloak と Microsoft Entra ID で確認。** OIDC は標準に沿っており、Keycloak 26 と、Entra ID の 1 つのテナントで確認しました（アプリロール。Entra ID のグループでの共有は未確認）。ほかの ID 基盤でも動く想定ですが、まだ試していません。
- **MCP クライアント。** MCP サーバーは付属のクライアント（`simkivo-mcp`）と、プロトコルのハンドシェイク・ツール・リソース・プロンプトで確認しました。ほかのクライアントは注意して接続し、ランを提案させる必要がなければ `read` のトークンを渡してください。
- **LLM への誘導攻撃（プロンプトインジェクション）。** Chat のアシスタントが読むテキスト（ランのラベルなど）に、アシスタントを操ろうとする指示が仕込まれる可能性があります。ジョブの投入とキャンセルは必ずユーザーの承認で止まるため影響は限られますが、LLM エージェントに固有のリスクとして残ります。
- **OpenCourant と Open MPI。** OpenCourant の MPI 版は Open MPI 4.1.1（Rocky Linux 9）と 4.1.2（Ubuntu 22.04）で確認済みで、4.1.6 では異常終了します。
- **文書の言語。** 各コンポーネントに英語の README と日本語の README（`README.ja.md`）があります。コードのコメントやテストデータの一部は日本語です。

## ライセンス

Copyright (C) 2026 Hiroshi Tanaka

Simkivo は、[MIT ライセンス](LICENSE-MIT)と [Apache License 2.0](LICENSE-APACHE) のどちらかを選んで利用できます（`MIT OR Apache-2.0`）。次の部分は例外です。

| 部分 | ライセンス |
|---|---|
| [`packages/simkivo-gmsh`](packages/simkivo-gmsh)（Gmsh によるメッシュ作成） | GPL-3.0-only |
| [`solvers/openfoam`](solvers/openfoam)（OpenFOAM の実行スクリプトと設定。一部は OpenFOAM のチュートリアルが元） | GPL-3.0-only |
| `packages/simkivo-model/src/simkivo_model/step_shell.py` とそのテスト（MeshNavo のコードが元） | MIT |
| [`docs/assets`](docs/assets) の動画と画像 | GPL-3.0-only（公開時のまま） |

導入方法は 2 つあります（[docs/SETUP.ja.md 6.1](docs/SETUP.ja.md#61-サーバー)）。Gmsh を含む `uv sync`（既定）と、含まない `UV_NO_GROUP=gmsh` の設定です。上のライセンスは Simkivo 自身のコードのものです。`simkivo-gmsh` と Gmsh 5 を含む環境は、他者に配布する場合に GPL と AGPL の条件も満たす必要があります。ネットワーク越しに他者に使わせる場合にも、必要になることがあります（[考慮点](docs/compliance/licensing-0.9.0.md#installations-with-gmsh)、英語）。0.8.0 までの版は GPL-3.0-only で公開したもので、今後もその条件で利用できます。確認した内容は [docs/compliance/licensing-0.9.0.md](docs/compliance/licensing-0.9.0.md)（英語）にあります。

特に断りがない限り、MIT OR Apache-2.0 の部分に取り込むことを意図して提出された貢献は、Apache-2.0 の定義に従い、追加の条件なしで同じデュアルライセンスになります。

## 商標とサードパーティのソフトウェア

- This offering is not approved or endorsed by OpenCFD Limited, producer and distributor of the OpenFOAM software via www.openfoam.com, and owner of the OPENFOAM® and OpenCFD® trade marks.（本ソフトウェアは OpenCFD Limited の承認・推奨を受けたものではありません。OpenCFD Limited は www.openfoam.com で OpenFOAM を開発・配布し、OPENFOAM® と OpenCFD® の商標を所有しています。）
- OpenFOAM（GPL-3.0）と OpenCourant（AGPL-3.0）は、クラスタ上で別のプログラムとして実行します。このリポジトリには含めていません。`solvers/opencourant/install.sh` は、OpenCourant の公式リリースをダウンロードし、SHA-256 を検証します。
- `solvers/openfoam/les/` の OpenFOAM の設定は、OpenFOAM のチュートリアル `incompressible/pisoFoam/LES/motorBike` を元にしています。motorBike の形状と、`incompressible/simpleFoam/motorBike` および `multiphase/interFoam/RAS/motorBike` のケース（定常空力と水かけの製品のひな形）は、実行時に利用者の OpenFOAM のインストールからコピーします。このリポジトリでは再配布していません。
- ソルバーのサンプルに使う OpenCourant の QA モデルは © Siemens Industry Software Inc. で、ライセンスは CC BY-NC 4.0（非商用のみ）です。このリポジトリには含めていません。`solvers/opencourant/fetch_samples.sh` でダウンロードします。
- OpenRadioss は各権利者の商標です。OpenCourant は OpenRadioss の独立したコミュニティ継続版です。
- Python と JavaScript の依存パッケージには、それぞれのライセンスが適用されます（`uv.lock` と `apps/dashboard/package-lock.json` を参照）。Gmsh は GPL-2.0-or-later で、5.0.0 のバイナリは全体として AGPL-3.0-or-later です。使うのは `simkivo-gmsh` だけです。任意で使う MeshNavo は MIT OR Apache-2.0 です。`packages/simkivo-model/src/simkivo_model/step_shell.py` は MeshNavo のプロジェクトのコードを元にしています（MIT。`packages/simkivo-model/LICENSES` を参照）。

## 作者

Hiroshi Tanaka（[@hirtanak](https://github.com/hirtanak)）
