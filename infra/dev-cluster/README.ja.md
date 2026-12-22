# 開発用クラスタ

[English](README.md)

Docker で動く小さなクラスタ 2 台です。Simkivo サーバーから SSH で接続します。開発や、実際の HPC が無い環境で Simkivo を試すために使います。

| クラスタ | スケジューラ | SSH | リソース（compose の制限） |
|---|---|---|---|
| `dev-slurm` | Slurm 21.08 | `127.0.0.1:2221` | 8 CPU、5 GB |
| `dev-pbs` | OpenPBS 23.06 | `127.0.0.1:2222` | 4 CPU、2.5 GB |

どちらも Ubuntu 22.04 で、OpenFOAM v2606 と Open MPI 4.1.2（OpenCourant の MPI 版に必要な版）が入っています。リポジトリの `solvers/` を `/opt/solvers` に読み取り専用でマウントします。ジョブのディレクトリは名前付きボリュームにあるので、作り直しても残ります。

```bash
infra/dev-cluster/setup-keys.sh          # 専用の鍵 ~/.ssh/simkivo_dev（パスフレーズなし、開発専用）
docker compose -f infra/dev-cluster/compose.yaml up -d --build
uv run simkivo --config examples/clusters.yaml check dev-slurm
```

- Docker に割り当てた CPU・メモリが 12 CPU・8 GB より少ない場合は、`compose.yaml` の `cpus` と `mem_limit` を下げてください。
- クラッシュのサンプルには、`solvers/dist/` に OpenCourant のリリースが必要です（`solvers/README.ja.md` を参照）。
- SSH は鍵認証だけを受け付けます（パスワードでのログインは無効）。munge の鍵は Slurm のイメージごとに乱数で作ります。ポートは 127.0.0.1 にだけ公開します。
- どちらのイメージにも、本人のアカウントで開くターミナルを試すための `alice` と `bob` があります。`uv run python infra/dev-cluster/check_terminal_accounts.py` で、それぞれが自分のアカウントとランにしか入れないことを Slurm で確かめます。
- `slurm/slurm.conf` の `ClusterName` を変えると、保存された古い状態のせいで Slurm が起動しません。`slurm-state` ボリュームの `clustername` を削除してください。
