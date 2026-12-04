# simkivo-cloud

[English](README.md)

Simkivo のクラウド HPC クラスタを作成・管理するパッケージです。Simkivo の API（Clusters ページ）から使います。クラウドごとに `simkivo.cloud` の entry point に登録するプラグインなので、入れていないクラウドは単に表示されません。

| モジュール | 内容 |
|---|---|
| `base.py` | `CloudProvisioner`：`schema`、`preflight`（読み取りだけの事前確認）、`plan`（承認用の作成物と時間単価）、`create_server`、`create_cluster`、`delete_cluster`、`delete_server`。進捗を段階ごとに報告する |
| `azure/` | Azure CycleCloud：Bicep で CycleCloud の VM・ネットワーク・ストレージ・マネージド ID を作り、CycleCloud を画面操作なしで初期化し、Slurm と OpenPBS のクラスタを作る。価格は Azure Retail Prices API から取る。Azure CLI（`az`、ログイン済み）と SSH を使い、Azure SDK は不要 |

秘密情報（CycleCloud の管理者パスワードと SSH 鍵）はサーバーごとに生成し、API のデータディレクトリ（`var/cloud/<サーバー>/`）に所有者だけが読める形で保存します。API から返したりログに出したりはしません。価格付きの計画を承認するまでは何も作りません。

Azure のクラスタには `simkivo` の cluster-init プロジェクト（サーバーのストレージロッカーに置く）を付け、通常の Ubuntu のノードの初回起動時に（Azure HPC イメージには入れない。OS の Open MPI が InfiniBand のスタックを置き換えるため） OpenFOAM v2606 と OS の Open MPI を入れます。クラスタを削除すると、CycleCloud がそのクラスタに残したディスクも削除します。

別のクラウドは、独自のパッケージで `CloudProvisioner` を実装し、`simkivo.cloud` に登録します。API と Dashboard の変更は不要です。
