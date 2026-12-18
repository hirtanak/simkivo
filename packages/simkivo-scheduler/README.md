# simkivo-scheduler

[日本語](README.ja.md)

Runs jobs on Slurm, PBS and Kubernetes clusters over SSH and manages cloud clusters. Used by the Simkivo API, and usable on its own through the `simkivo` command or from Python.

| Module | Contents |
|---|---|
| `config.py` | `clusters.yaml` schema: SSH transport (key file or ssh-agent, jump host, host-key checking), scheduler, job environment (`solvers_root`, `modules`, `setup`, `env`), defaults, cloud sections, `price_per_core_hour` |
| `transport.py` | SSH (asyncssh) and local execution, file upload and download |
| `adapters/` | Slurm, PBS and Kubernetes (`kubectl` on the host reached over SSH): job script templates, submit, status, cancel |
| `cluster.py` | One object per cluster: transport + scheduler adapter + provider |
| `providers.py` | Cluster lifecycle: on-premises (always ready), AWS ParallelCluster (`pcluster` CLI), Azure CycleCloud (REST status, `cyclecloud` CLI start and terminate). The cloud providers are **experimental** |
| `check.py` | Readiness check and solver deployment |

The cluster registry is read from `--config`, `$SIMKIVO_CLUSTERS`, `./clusters.yaml` or `~/.config/simkivo/clusters.yaml`, in that order. See `examples/clusters.yaml` for annotated examples. Credentials never go in this file.

```bash
simkivo clusters                                   # list configured clusters
simkivo check CLUSTER                              # connection, scheduler, queue, workdir, solvers, MPI
simkivo deploy-solvers CLUSTER [--opencourant]     # copy solver wrappers (and install OpenCourant)
simkivo submit CLUSTER --name hello --ntasks 2 --wait -- 'mpirun -np $SIMKIVO_NPROCS hostname'
simkivo status | wait | cancel CLUSTER JOB_ID
simkivo tail CLUSTER PATH                          # tail a remote file
simkivo render CLUSTER --name x -- 'cmd'           # print the job script without submitting
simkivo cluster-status | cluster-start | cluster-stop CLUSTER   # cloud clusters
```

Every job script exports `SIMKIVO_NPROCS`, `SIMKIVO_THREADS`, `SIMKIVO_JOB_ID` and `SIMKIVO_SOLVERS`, applies the cluster's modules, setup lines and environment, and writes `[simkivo] start` / `[simkivo] end` stamps used for core-hour accounting. Without an explicit work directory, every job gets a fresh directory `<name>-<date>-<time>-<random>` under `workdir_root`.

```python
from simkivo_scheduler import Cluster, JobSpec, Resources, load_config

cluster = Cluster.from_config(load_config(), "dev-slurm")
job = await cluster.submit(JobSpec(name="hello", commands=["hostname"],
                                   resources=Resources(ntasks_per_node=2)))
status = await cluster.wait(job.job_id)
```
