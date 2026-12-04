# simkivo-cloud

[日本語](README.ja.md)

Creates and manages cloud HPC clusters for Simkivo. Used by the Simkivo API (Clusters page); each cloud is a plugin in the `simkivo.cloud` entry point group, so a cloud that is not installed is simply absent.

| Module | Contents |
|---|---|
| `base.py` | `CloudProvisioner`: `schema`, `preflight` (read-only checks), `plan` (resources and hourly prices to approve), `create_server`, `create_cluster`, `delete_cluster`, `delete_server`, with step-by-step progress |
| `azure/` | Azure CycleCloud: the CycleCloud VM, network, storage and managed identity from a Bicep template; headless CycleCloud setup; Slurm and OpenPBS clusters; prices from the Azure Retail Prices API. Drives the Azure CLI (`az`, logged in) and SSH; needs no Azure SDK |

Secrets (the CycleCloud admin password and the SSH key) are generated per server and stored owner-only under the API's data directory (`var/cloud/<server>/`); they are never returned by the API or written to logs. Nothing is created before the plan, with its prices, has been approved.

Azure clusters get the `simkivo` cluster-init project (uploaded to the server's storage locker): it installs OpenFOAM v2606 with the OS Open MPI on plain Ubuntu nodes at first boot (not on the Azure HPC images, whose InfiniBand stack the OS Open MPI would replace). Deleting a cluster also deletes the disks CycleCloud left for it.

A new cloud implements `CloudProvisioner` in its own package and registers it under `simkivo.cloud`; the API and dashboard need no change.
