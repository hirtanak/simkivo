# Development clusters

[日本語](README.ja.md)

Two small clusters in Docker, reachable over SSH from the Simkivo server, for development and for trying Simkivo without a real HPC system.

| Cluster | Scheduler | SSH | Resources (compose limits) |
|---|---|---|---|
| `dev-slurm` | Slurm 21.08 | `127.0.0.1:2221` | 8 CPUs, 5 GB |
| `dev-pbs` | OpenPBS 23.06 | `127.0.0.1:2222` | 4 CPUs, 2.5 GB |

Both are Ubuntu 22.04 with OpenFOAM v2606 and Open MPI 4.1.2 (the version the OpenCourant MPI build needs). The repository's `solvers/` directory is mounted read-only at `/opt/solvers`. Job directories live in named volumes and survive rebuilds.

```bash
infra/dev-cluster/setup-keys.sh          # dedicated key ~/.ssh/simkivo_dev (no passphrase, dev only)
docker compose -f infra/dev-cluster/compose.yaml up -d --build
uv run simkivo --config examples/clusters.yaml check dev-slurm
```

- Lower `cpus` and `mem_limit` in `compose.yaml` if Docker has less than 12 CPUs / 8 GB.
- Crash samples need the OpenCourant release under `solvers/dist/` (see `solvers/README.md`).
- SSH accepts keys only (password login is disabled). Each Slurm image gets its own random munge key. The ports are bound to 127.0.0.1.
- Both images also have the accounts `alice` and `bob`, for personal terminal accounts. `uv run python infra/dev-cluster/check_terminal_accounts.py` checks on Slurm that each reaches only their own account and runs.
- If you change `ClusterName` in `slurm/slurm.conf`, Slurm refuses to start with the old saved state; delete `clustername` in the `slurm-state` volume.
