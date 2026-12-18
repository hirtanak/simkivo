# simkivo-scheduler

[English](README.md)

SSH 経由で Slurm / PBS / Kubernetes クラスタにジョブを投入し、クラウドのクラスタを管理します。Simkivo の API が使うほか、`simkivo` コマンドや Python から単独でも使えます。

| モジュール | 内容 |
|---|---|
| `config.py` | `clusters.yaml` のスキーマ：SSH 接続（鍵ファイルまたは ssh-agent、踏み台、ホスト鍵の確認）、スケジューラ、ジョブ環境（`solvers_root`、`modules`、`setup`、`env`）、既定値、クラウドの設定、`price_per_core_hour` |
| `transport.py` | SSH（asyncssh）とローカル実行、ファイルの転送 |
| `adapters/` | Slurm、PBS、Kubernetes（SSH で入ったホストの `kubectl`）：ジョブスクリプトのテンプレート、投入、状態、キャンセル |
| `cluster.py` | クラスタごとのオブジェクト（接続＋スケジューラ＋プロバイダ） |
| `providers.py` | クラスタのライフサイクル：社内（常に利用可）、AWS ParallelCluster（`pcluster` CLI）、Azure CycleCloud（状態は REST、起動・停止は `cyclecloud` CLI）。クラウドのプロバイダは**実験的**な機能 |
| `check.py` | 接続診断とソルバーの配置 |

クラスタの登録ファイルは、`--config`、`$SIMKIVO_CLUSTERS`、`./clusters.yaml`、`~/.config/simkivo/clusters.yaml` の順に探します。記入例は `examples/clusters.yaml` にあります。資格情報はこのファイルに書きません。

```bash
simkivo clusters                                   # 登録されたクラスタの一覧
simkivo check CLUSTER                              # 接続・スケジューラ・キュー・作業領域・ソルバー・MPI を診断
simkivo deploy-solvers CLUSTER [--opencourant]     # ソルバーのラッパーをコピー（OpenCourant も導入）
simkivo submit CLUSTER --name hello --ntasks 2 --wait -- 'mpirun -np $SIMKIVO_NPROCS hostname'
simkivo status | wait | cancel CLUSTER JOB_ID
simkivo tail CLUSTER PATH                          # リモートのファイルの末尾を表示
simkivo render CLUSTER --name x -- 'cmd'           # 投入せずにジョブスクリプトを表示
simkivo cluster-status | cluster-start | cluster-stop CLUSTER   # クラウドのクラスタ
```

ジョブスクリプトは `SIMKIVO_NPROCS`、`SIMKIVO_THREADS`、`SIMKIVO_JOB_ID`、`SIMKIVO_SOLVERS` を設定し、クラスタの module・setup 行・環境変数を適用します。また、コア時間の集計に使う `[simkivo] start` / `[simkivo] end` の時刻を出力します。作業ディレクトリを指定しない場合、ジョブごとに `workdir_root` の下に新しいディレクトリ（`<名前>-<日付>-<時刻>-<乱数>`）を作ります。

```python
from simkivo_scheduler import Cluster, JobSpec, Resources, load_config

cluster = Cluster.from_config(load_config(), "dev-slurm")
job = await cluster.submit(JobSpec(name="hello", commands=["hostname"],
                                   resources=Resources(ntasks_per_node=2)))
status = await cluster.wait(job.job_id)
```
