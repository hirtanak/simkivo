# Simkivo setup guide

[日本語版はこちら / Japanese](SETUP.ja.md)

This guide sets up Simkivo from scratch: one server that runs the dashboard and the API, one or more HPC clusters reached over SSH, and optionally a local LLM (Ollama) for the chat assistant. All addresses, user names and host names below are placeholders; replace them with your own.

## 1. Architecture

```mermaid
flowchart LR
  subgraph clients["Client PCs (browser)"]
    B["Browser"]
  end
  subgraph server["Simkivo server"]
    W["Dashboard<br/>server.mjs (Next.js)<br/>HTTPS :8443, HTTP :8080 → HTTPS<br/>IP allowlist"]
    A["API (FastAPI)<br/>127.0.0.1:8000<br/>SQLite, results, case builder<br/>(CadQuery, MeshNavo, VTK)"]
    W -- "/api/* (loopback)" --> A
  end
  subgraph llm["LLM host (optional)"]
    O["Ollama :11434"]
  end
  subgraph hpc["HPC clusters"]
    L["Login node<br/>Slurm or PBS<br/>OpenFOAM, Open MPI, OpenCourant"]
    C["Compute nodes"]
    L --> C
  end
  subgraph cloud["Cloud control planes (optional)"]
    P["AWS ParallelCluster API"]
    Q["Azure CycleCloud REST"]
  end
  B -- "HTTPS :8443" --> W
  A -- "HTTP :11434" --> O
  A -- "SSH :22 (key auth)<br/>submit / poll / copy" --> L
  A -- "HTTPS" --> P
  A -- "HTTPS" --> Q
```

Plain-text version:

```
Browser ──HTTPS :8443──▶ Dashboard (server.mjs) ──loopback──▶ API 127.0.0.1:8000 ──SSH :22──▶ cluster login node ──▶ compute nodes
                         TLS, IP allowlist, login             SQLite, results,      ──HTTP :11434──▶ Ollama (optional)
                                                               case builder          ──HTTPS──▶ ParallelCluster / CycleCloud (optional)
```

What happens in a run:

1. The API builds the case on the server: parametric CAD (CadQuery), meshing (MeshNavo), solver input decks.
2. It copies the case to the cluster over SSH, writes a Slurm or PBS job script and submits it.
3. It polls the scheduler and the solver logs (live progress), then fetches the results as one archive.
4. It computes KPIs and 3D views, and the dashboard shows them.

The cluster only needs SSH access. Nothing on the cluster connects back to the server.

## 2. Required resources

### Simkivo server

| Item | Requirement |
|---|---|
| OS | macOS (Apple silicon, tested) or Linux (x86_64 / arm64) |
| CPU / memory | 4 cores, 8 GB minimum. 16 GB is recommended if you open large 3D results (transient CFD) |
| Disk | About 5 GB for the Python and Node environments, plus results: about 1 GB for a 10-second LES run, a few MB for a steady case |
| Software | [uv](https://docs.astral.sh/uv/) (installs Python 3.12), Node.js 20.9 or later, OpenSSL, Git, OpenSSH client |
| Docker | Only for the local development clusters (section 6) |

### Local development clusters (optional, Docker)

| Item | Requirement |
|---|---|
| Docker | Docker Desktop or Docker Engine with Compose |
| CPU / memory given to Docker | 12 CPUs / 8 GB to match `infra/dev-cluster/compose.yaml` (Slurm 8 CPUs / 5 GB, PBS 4 CPUs / 2.5 GB). Lower `cpus` and `mem_limit` there on smaller machines |
| Disk | About 4.5 GB of images, plus job directories |

### HPC cluster (each)

| Item | Requirement |
|---|---|
| Scheduler | Slurm or OpenPBS / PBS Pro on the login node (`sbatch`/`squeue`/`sacct` or `qsub`/`qstat`/`qdel`), or Kubernetes 1.33 or later with `kubectl` on a submission host (option C below) |
| Shared file system | The job directory (`workdir_root`) and the solver wrappers (`solvers_root`) must be visible on the login and compute nodes |
| OpenFOAM | v2606 (openfoam.com). Set `OPENFOAM_ROOT` if it is not in `/usr/lib/openfoam/openfoam2606` |
| MPI | Open MPI 4.1.x. The OpenCourant MPI build is verified with 4.1.1 (Rocky Linux 9) and 4.1.2 (Ubuntu 22.04); it crashes with 4.1.6 |
| OpenCourant | Installed by `simkivo deploy-solvers --opencourant`. The login node then needs outbound HTTPS to github.com, or copy the release in yourself |
| Access | An SSH account with key authentication |

### Azure (optional, clusters created from the dashboard)

| Item | Requirement |
|---|---|
| Azure CLI | `az` on the Simkivo server, logged in (`az login`) as the user who will own the resources |
| Permissions | Owner, or Contributor plus User Access Administrator, on the subscription: the CycleCloud VM's managed identity gets roles there |
| Quota | vCPUs for the VM families in the plan (AMD `Das_v7` / `Fas_v7` first, Intel when AMD is short) and Spot vCPUs for compute nodes. The plan warns when the quota is too small |
| Network | Outbound HTTPS from the Simkivo server to Azure, and SSH and HTTPS to the CycleCloud VM's public IP (open only to the address you give) |

### LLM host (optional)

| Item | Requirement |
|---|---|
| Software | [Ollama](https://ollama.com) |
| Model | The default `qwen4-ja:35b-a3b-iq4xs` is a 32 GB download (two GGUF files) and takes about 32 GB of GPU or unified memory when loaded. It is not in the Ollama library: build it once as below. `qwen3.5:35b-a3b-q4_K_M` (`ollama pull`, about 24 GB) is simpler but answers fewer CAE tasks correctly. Any Ollama model with tool calling can be chosen per chat |
| Placement | The same machine as the server (simplest), or another machine on the LAN |

Without an LLM, everything except the Chat page works.

**The default local model.** `qwen4-ja:35b-a3b-iq4xs` is the community build [mattyatea/Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-GGUF](https://huggingface.co/mattyatea/Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-GGUF) (Apache 2.0) of Qwen4-35B-A3B: it cannot write simplified Chinese or Hangul into Japanese answers and otherwise behaves like Qwen4. On the [LLM bench](BENCH.md) it passed 60/72 Japanese and 63/72 English trials, against 38 and 35 for `qwen3.5:35b-a3b-q4_K_M` ([results](https://github.com/hirtanak/simkivo/wiki/Local-LLM-Upgrade-Benchmark)). It needs Ollama 0.40.21 or later. Import it once on the LLM host:

```bash
hf download mattyatea/Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-GGUF --include "*-of-00002.gguf" --local-dir ~/models/qwen4-ja
cat > ~/models/qwen4-ja/Modelfile <<'MF'
FROM ./Qwen4-35B-A3B-UD-IQ4_XS-JA-NoZhLeak-00001-of-00002.gguf
RENDERER qwen4
PARSER qwen4
PARAMETER min_p 0.05
MF
cd ~/models/qwen4-ja && ollama create qwen4-ja:35b-a3b-iq4xs -f Modelfile
```

`min_p` must stay at 0.01 or more (or `top_k` at 40 or less): that is what keeps the removed tokens out of the answer. Japanese answers still contain some English words (about 1 trial in 5).

**Offline and online LLMs.** `SIMKIVO_LLM_MODE` decides where chat conversations may go:

| Mode | Chat providers | Data leaves the site |
|---|---|---|
| `offline` (default) | Local LLM (Ollama) only. The cloud API clients are never loaded | No |
| `online` | Claude API (`claude-opus-5-5` by default) or OpenAI API (`gpt-6.2-sol` by default) | Yes, to Anthropic or OpenAI |
| `hybrid` | Any of them, chosen per chat when it is created | Only for Claude and OpenAI chats |

A chat stays bound to its provider: a Claude or OpenAI chat can still be read in `offline` mode but not continued. The cloud APIs need `pip install 'simkivo-api[online]'` (or `simkivo-llm[anthropic]` / `simkivo-llm[openai]`) and an API key (section 5). The [LLM bench](BENCH.md) compares the models on the same CAE tasks. With a local model the numbers in answers are less reliable than with Claude; the tables the tools return are exact either way.

## 3. Network and ports

| From | To | Port | Purpose | Exposure |
|---|---|---|---|---|
| Client PCs | Server | TCP 8443 (HTTPS) | Dashboard | Allowed sources only (`SIMKIVO_ALLOW`) |
| Client PCs | Server | TCP 8080 (HTTP) | Redirect to HTTPS only | Same as above. Set `SIMKIVO_HTTP_PORT=` to disable |
| Dashboard | API | TCP 8000 | API proxy | **Loopback only** (127.0.0.1). Never expose it |
| Server | Cluster login node | TCP 22 (SSH) | Copy cases, submit, poll, fetch results | Outbound from the server |
| Server | LLM host | TCP 11434 (HTTP) | Chat | Ollama has **no authentication**: restrict it with a firewall to the server's address, or use an SSH tunnel |
| Server | AWS / CycleCloud | TCP 443 | Cloud cluster start, stop and status | Outbound |
| Server | Azure management, CycleCloud VM | TCP 443, 22 | Create and manage Azure servers and clusters; SSH to cluster nodes goes through the CycleCloud VM | Outbound. The VM's NSG admits only the address given when it was created |
| Cluster nodes (Azure) | dl.openfoam.com, Ubuntu archive, bootstrap.pypa.io, github.com | TCP 443 / 80 | OpenFOAM and Open MPI packages and pip for CycleCloud's Slurm installer at first boot, OpenCourant download | Outbound from the cluster's subnet (Azure's default outbound access) |
| Login node | github.com | TCP 443 | OpenCourant download (one time) | Outbound, optional |
| Server (local) | Dev clusters | TCP 2221, 2222 | SSH into the Docker clusters | Bound to 127.0.0.1 |

## 4. Address and access settings

Site-specific values go in `local.env` in the repository root. It is listed in `.gitignore`, so it is never committed. Start from the template:

```bash
cp local.env.example local.env
chmod 600 local.env
```

| Variable | Default | Meaning |
|---|---|---|
| `SIMKIVO_ALLOW` | `127.0.0.1/32,::1/128` | Comma-separated CIDRs that may connect to the dashboard. Add your LAN, for example `127.0.0.1/32,::1/128,192.168.1.0/24`, or single client addresses. Other sources are refused and logged |
| `SIMKIVO_OLLAMA_URL` | `http://localhost:11434` | Ollama endpoint, for example `http://192.168.1.20:11434` |
| `SIMKIVO_LLM_MODEL` | `qwen4-ja:35b-a3b-iq4xs` | Default local chat model (built from a GGUF, see section 2, LLM host); `qwen3.5:35b-a3b-q4_K_M` is the simpler choice that `ollama pull` fetches |
| `SIMKIVO_LLM_MAX_TOKENS` | `16000` | Longest answer a local model may generate (Ollama `num_predict`); stops a model that keeps repeating itself |
| `SIMKIVO_LLM_MODE` | `offline` | `offline`, `online` or `hybrid` (see section 2, LLM host) |
| `SIMKIVO_CLAUDE_MODEL` / `SIMKIVO_CLAUDE_EFFORT` | `claude-opus-5-5` / `medium` | Claude model and effort (`low` to `max`) for online chats |
| `SIMKIVO_OPENAI_MODEL` / `SIMKIVO_OPENAI_EFFORT` | `gpt-6.2-sol` / `medium` | OpenAI model and reasoning effort for online chats |
| `SIMKIVO_OPENAI_COMPAT_URL` / `SIMKIVO_OPENAI_COMPAT_MAX_TOKENS` | `http://localhost:8000/v1` / `8192` | Local server with an OpenAI-compatible Chat Completions API (provider `openai_compat`: mlx-lm, vLLM, llama-server) and the longest answer it may generate; keep prompt + answer inside the server's context. `SIMKIVO_OPENAI_COMPAT_KEY` is sent as a bearer token when set. Once the URL is set, its models can be chosen in Chat; `SIMKIVO_OPENAI_COMPAT_MODEL` is the one preselected (default: the first the server lists) |
| `SIMKIVO_STUDY_BUDGET_USD` / `SIMKIVO_STUDY_MAX_RUNS` | `100` / `1000` | Default study budget (each study can override it) |
| `SIMKIVO_SURROGATE_HOST` | – | `user@host` that trains neural-network surrogates over SSH (key-based, `BatchMode`); unset: next to the API, which then needs `torch` |
| `SIMKIVO_SURROGATE_PYTHON` | `python3` | Command that runs Python on that host, with numpy and PyTorch (e.g. `~/venv/bin/python`; for a Pascal GPU a CUDA 12.6 build). A site may put its own wrapper in front, e.g. one that frees the GPU from other services for the job: `~/bin/gpu-wrapper ~/venv/bin/python` |
| `SIMKIVO_FIELD_EPOCHS` / `SIMKIVO_FIELD_TIMEOUT_S` | `200` / `7200` | Epochs of a neural surface-field surrogate and the time limit of its training (it uses the same host, Python and GPU check as the neural KPI surrogates, needing at least 2500 MB of GPU memory) |
| `SIMKIVO_SURROGATE_MIN_GPU_MB` / `SIMKIVO_SURROGATE_GPU_WAIT_S` | `1024` / `0` | Free GPU memory a training needs when it starts, and how long it waits for it; then `auto` trains on the CPU (the device column says why) and `cuda` fails |
| `SIMKIVO_SURROGATE_SSH_KEY` / `SIMKIVO_SURROGATE_DEVICE` / `SIMKIVO_SURROGATE_TIMEOUT_S` | – / `auto` / `900` | SSH key; `auto`, `cpu` or `cuda`; time limit of one training |
| `SIMKIVO_CLUSTERS` | `examples/clusters.yaml` | Cluster registry. Keep your real one outside the repository, for example `~/.config/simkivo/clusters.yaml` |
| `SIMKIVO_HTTPS_PORT` / `SIMKIVO_HTTP_PORT` | `8443` / `8080` | Dashboard ports (`SIMKIVO_HTTP_PORT=` disables the redirect) |

**TLS certificate.** On first start, `infra/web/gen-tls.sh` creates a local CA and a server certificate in `var/tls/`. The certificate's names are the host name, `<host>.local`, `localhost` and every IPv4 address of the machine at that moment.

- **Address changes:** if the server's address changes, re-run `infra/web/gen-tls.sh` and restart. The CA stays the same.
- **Client trust:** install `var/tls/ca.crt` (never `ca.key`) on each client once, as a trusted root:
  - **macOS:** `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.crt`
  - **Windows:** open `ca.crt`, choose Install Certificate, then Local Machine, then Trusted Root Certification Authorities.
  - **iOS / iPadOS:** install the profile, then enable it under Settings › General › About › Certificate Trust Settings.
- **Renewal:** server certificates last 397 days. Re-run `gen-tls.sh` to renew.

**Ollama on another machine.** Make Ollama listen on the LAN (`OLLAMA_HOST=0.0.0.0:11434`) and allow only the Simkivo server's address in that machine's firewall. For a Mac, `infra/macstudio-llm-lan` contains a pf-based helper (`llm-lan open | close | status`). Alternatively, keep Ollama on loopback and use an SSH tunnel:

```bash
ssh -fN -L 11435:127.0.0.1:11434 USER@OLLAMA_HOST
# local.env: SIMKIVO_OLLAMA_URL=http://127.0.0.1:11435
```

## 5. Authentication and credentials

| What | How | Where it is stored |
|---|---|---|
| Dashboard login | User name + password. `uv run simkivo-api user add NAME` (prompts twice), `user passwd NAME` (also logs that user out everywhere), `user delete NAME`, `user list`. There is no self sign-up | `var/simkivo.db`, password hashed with scrypt |
| Sessions | Signed cookie, HttpOnly, Secure, SameSite=Strict, valid for 7 days (12 hours after single sign-on, `SIMKIVO_OIDC_SESSION_HOURS`). Five failed logins from one address lock that address out for 10 minutes | Signing key `var/secret.key` (created with mode 600). Deleting it invalidates all sessions |
| CSRF | Every state-changing request must carry the `X-SIMKIVO-CSRF: 1` header (the dashboard adds it, cross-site pages cannot) | – |
| Data separation | Each user sees only their own runs, chats and events | – |
| Cluster access | SSH key authentication. `key_file` in `clusters.yaml`, or the ssh-agent when it is omitted. Optional `jump_host` | Your key files. `clusters.yaml` holds paths only, never keys |
| Cluster host keys | `strict_host_key: true` (the default) checks `~/.ssh/known_hosts`. Confirm the fingerprint when you connect the cluster on the Clusters page, or connect once with `ssh` first. `false` is for the local Docker clusters only | `~/.ssh/known_hosts` |
| AWS ParallelCluster | `pcluster` CLI with the normal AWS credential chain (`profile` in `clusters.yaml`, environment, SSO) | `~/.aws/` |
| Azure (created from the dashboard) | The server's `az login`. Each CycleCloud server gets a new SSH key and admin password, never reused, removed with the server | `var/cloud/<server>/` (owner-only) |
| Azure CycleCloud (existing) | Status: REST with basic auth from the environment variable named by `credentials_env` (default `CYCLECLOUD_CREDENTIALS=user:password`). Start and stop: the `cyclecloud` CLI after `cyclecloud initialize` | Environment or `local.env` (mode 600), CycleCloud CLI config |
| Ollama | None (see section 4) | – |
| Claude API (online and hybrid modes) | `ANTHROPIC_API_KEY`, or an `ant auth login` profile of the user running the API | Environment or `local.env` (mode 600); never in the repository |
| OpenAI API (online and hybrid modes) | `OPENAI_API_KEY` | Environment or `local.env` (mode 600); never in the repository |
| API tokens (scripts, CI, MCP clients) | `Authorization: Bearer skv_...`. Made on the **API tokens** page or with `simkivo-api token create NAME`; scopes read / write / admin, 90 days by default, 120 requests per minute. See [MCP.md](MCP.md) | Only a SHA-256 of the token in `var/simkivo.db`; shown once when made |

Notes:

- **Who may use a cluster.** A cluster is open (every logged-in user runs on it) until it is restricted on the Clusters page (**Access**): then only its members and administrators see it. Members are users or groups (from single sign-on, or `simkivo-api user groups`) with a role:
  - *user*: runs on it and opens its terminal.
  - *manager*: also starts and stops it, deploys solvers, changes its settings and its members. The connection (host, login, key, cloud provider) stays with administrators, and so does every setting of a cluster that runs on the Simkivo server itself (transport `local`).
  Administrators do everything on every cluster, and only they add or remove clusters and create, start, stop or delete cloud servers. The rules are kept by cluster name, so they work for `clusters.yaml` clusters too. Runs already queued keep running when someone loses access, and stay theirs to read.
- Chat actions that start or cancel jobs always stop and wait for the user's approval, also when an MCP client asks for them.
- Logs, the audit trail, health checks, backups and `simkivo-api doctor`: see [OPERATIONS.md](OPERATIONS.md).
- Never commit `var/`, `local.env`, keys or a real `clusters.yaml`. The repository's `.gitignore` covers the first three.

**Single sign-on (OIDC, optional).** Register Simkivo as a web application at your identity provider (Microsoft Entra ID, Keycloak, Google, ...) with the redirect URL `https://<server>:8443/api/auth/oidc/callback`, then set `SIMKIVO_OIDC_ISSUER`, `SIMKIVO_OIDC_CLIENT_ID`, `SIMKIVO_OIDC_CLIENT_SECRET` and `SIMKIVO_OIDC_REDIRECT_URL` in `local.env` (see `local.env.example`). The login page then offers **Sign in with …**. The Simkivo server needs outbound HTTPS to the provider; browsers need to reach it too.
- Who may sign in: `SIMKIVO_OIDC_ALLOWED_ROLES` (the `roles` claim; best for Entra ID), `SIMKIVO_OIDC_ALLOWED_GROUPS` and/or `SIMKIVO_OIDC_ALLOWED_DOMAINS` (email domains); an account must meet every one that is set.
- Administrators: accounts in `SIMKIVO_OIDC_ADMIN_ROLES` or `SIMKIVO_OIDC_ADMIN_GROUPS`, for as long as they are in it (checked at each sign-in). An administrator made on the Users page or with `simkivo-api user role NAME admin` stays one.
- When someone leaves: a single sign-on lasts 12 hours (`SIMKIVO_OIDC_SESSION_HOURS`), so an account ended at the provider is out by then. Their API tokens pause 30 days after their last sign-in (`SIMKIVO_OIDC_TOKEN_IDLE_DAYS`) and work again after the next one. To end everything at once, press **Disable** on the Users page (or `simkivo-api user disable NAME`): sessions, API tokens, terminals and accounts that Simkivo made on clusters stop, and jobs they submitted themselves there are cancelled. Their Simkivo runs go on and their data stays.
- First sign-in creates the user, named after the email. To keep an existing local user's runs, first run `simkivo-api user email NAME their@email`: the account with that (verified) email is linked to that user.
- `SIMKIVO_AUTH=both` (default with OIDC) keeps local passwords working, for example an administrator's emergency login; `oidc` turns them off.
- `simkivo-api doctor` checks the settings and that the provider answers. Failed sign-ins are in the audit trail, with Entra ID's error code (`AADSTS...`).

**Microsoft Entra ID, step by step** (Entra admin center, as an administrator of the tenant):

1. **App registrations → New registration**: accounts in this organizational directory only; redirect URI of type **Web**, `https://<server>:8443/api/auth/oidc/callback`. Use the name people open Simkivo with; it must match `SIMKIVO_OIDC_REDIRECT_URL` exactly.
2. **App roles**: create `Simkivo.User` and `Simkivo.Admin` (these are the *values*), allowed member type **Users/Groups**.
3. **Token configuration → Add optional claim → ID**: `email`. To share studies with groups, also **Add groups claim → Groups assigned to the application**.
4. **Certificates & secrets**: a new client secret. Copy its *value* into `SIMKIVO_OIDC_CLIENT_SECRET` and note when it expires: sign-in stops then.
5. **API permissions**: Microsoft Graph, delegated `openid`, `email` and `profile`; **Grant admin consent**.
6. **Enterprise applications → the application → Properties**: **Assignment required** = Yes. Under **Users and groups**, assign people to one of the two roles. Assigning a group to a role needs Entra ID P1 or P2.
7. In `local.env` (then restart the API):

```bash
SIMKIVO_OIDC_ISSUER=https://login.microsoftonline.com/<tenant ID>/v2.0
SIMKIVO_OIDC_CLIENT_ID=<application (client) ID>
SIMKIVO_OIDC_CLIENT_SECRET=<secret value>
SIMKIVO_OIDC_REDIRECT_URL=https://<server>:8443/api/auth/oidc/callback
SIMKIVO_OIDC_NAME=Microsoft
SIMKIVO_OIDC_ALLOWED_ROLES=Simkivo.User
SIMKIVO_OIDC_ADMIN_ROLES=Simkivo.Admin
```

Simkivo may stay on a private network: Entra ID never connects to it, only the browser is sent back. Always set `SIMKIVO_OIDC_ALLOWED_ROLES`, and do not rely on **Assignment required** alone: in our test an account whose assignments had just been removed still got through Entra ID, and only this setting stopped it. Do not limit sign-in by email domain here: Entra ID's `email` can be missing or changed.

## 6. Installation from scratch

### 6.1 Server

```bash
git clone https://github.com/<owner>/simkivo.git
cd simkivo
uv sync                                    # Python 3.12 environment and all packages
uv run pytest                              # optional: unit tests
(cd apps/dashboard && npm ci && npm run build)
cp local.env.example local.env && chmod 600 local.env   # then edit (section 4)
uv run simkivo-api user add USERNAME      # first login
```

`uv sync` builds [MeshNavo](https://github.com/hirtanak/MeshNavo), the mesher of the crash box, from source where it has no wheel: that needs Rust (checked with 1.100.1) and a C linker. There are wheels for macOS arm64 and Linux arm64 (glibc 2.28 or later), not for x86_64. What it can mesh and how its meshes differ from Gmsh's: [simkivo-model](../packages/simkivo-model/README.md#meshnavo-the-mesher-of-the-crash-box).

**Gmsh is not installed.** It is GPL and, in version 5, AGPL software ([why it is left out](compliance/licensing-0.9.0.md#gmsh-is-left-out)). Only the product `bench_cylinder` and crash box runs with `mesher: gmsh` need it: all crash box runs from before 0.9.0, and so further trials under their conditions. To add it for your own use:

```bash
uv sync --group gmsh                       # a later `uv sync` without the group removes it again
```

Simkivo 0.8.0 used Gmsh 4.15.2; the group installs 5.0.0, which makes other meshes of tubes with beads ([comparison](validation/0.9.0-release-qualification.md#gmsh-4152-and-500)). To repeat an earlier run exactly, use a checkout of `v0.8.0`.

**From the wheels** of a release instead of a checkout (API, CLI and libraries; not the dashboard):

```bash
uv venv --python 3.12 simkivo && cd simkivo          # with the *.whl files of the release in ../dist
uv pip install --python bin/python "simkivo-model[meshnavo] @ file://$(ls "$PWD"/../dist/simkivo_model-*.whl)" \
  $(ls ../dist/*.whl | grep -v simkivo_model-)
```

Without the extra `meshnavo` everything works except the crash box, which says what is missing. For a machine without network or Rust, build the MeshNavo wheel once on a machine with the same platform and Python (`uv build` or `pip wheel meshnavo`) and install it with the others.

**Update an installation from the wheels** (`scripts/check_upgrade.sh` does this with every release, from 0.8.0 and back):

```bash
bin/simkivo-api backup --dir ../backup                # with the API stopped; keep the old *.whl files as well
uv pip install --python bin/python "simkivo-model[meshnavo] @ file://$(ls "$PWD"/../dist/simkivo_model-*.whl)" \
  $(ls ../dist/*.whl | grep -v simkivo_model-)
uv pip uninstall --python bin/python gmsh             # came with 0.8.0; an installer does not remove it by itself
bin/simkivo-api db upgrade && bin/simkivo-api kpis backfill
```

`kpis backfill` adds what says whether a peak force of an earlier crash box run can be relied on. Until it has run, those runs are not ranked by their peak force.

To go back, install the old wheels and put the backup in place of `simkivo.db`: an older version cannot read a newer database.

Checked platforms: Linux x86_64 (all tests) and macOS arm64 (in daily use). Others, and an installation without network, are not tested.

Runs, studies and models of 0.8.0 stay readable. They do not say which Gmsh version meshed them, so they count as "gmsh of unknown version": new runs are not ranked with them, and a model of them cannot propose or check new designs. Start a new DOE to go on with a study.

Cases that need a mesher that is not installed are refused before a run is created; Simkivo never uses another mesher instead, because the meshes and so the results differ. `scripts/services.sh` starts what is installed and installs nothing. **After every update of the checkout (`git pull`), run `uv sync` (with `--group gmsh` if you added it), build the dashboard, then `scripts/services.sh restart`.**

### 6.2 A cluster to run on

**Option A: local Docker clusters (development and trying things out)**

```bash
infra/dev-cluster/setup-keys.sh            # creates ~/.ssh/simkivo_dev and the authorized_keys file
# OpenCourant release for the containers (see solvers/README.md, "Local dev clusters: OpenCourant and samples")
docker compose -f infra/dev-cluster/compose.yaml up -d --build
uv run simkivo --config examples/clusters.yaml check dev-slurm
```

**Option B: an existing Slurm or PBS cluster, from the dashboard (administrators)**

1. Put the Simkivo server's public key in `~/.ssh/authorized_keys` of your user on the login node. A key with a passphrase works through ssh-agent only.
2. On the Clusters page choose **Connect cluster**, enter the login node, user and key file, and press **Test connection**. On the first connection, compare the fingerprint shown with the one your administrator gives before you trust the host; it is then added to `~/.ssh/known_hosts`. A key that differs from the one on record cannot be accepted here.
3. Simkivo finds the scheduler (Slurm, OpenPBS or PBS Professional; Torque is not supported), its queues, node sizes, time limits, MPI modules and OpenFOAM, and fills in the form. Check the job and solvers directories: both must be on a file system the compute nodes share. Account, scheduler options (`--qos=long`, `-l place=scatter:excl`), shell lines and environment variables are under **More settings**.
4. On the cluster's card, run **Deploy solvers**, then **Test job**: a job of at most 5 minutes that checks, on the compute nodes, the shared directory, MPI across two nodes (if allowed), OpenFOAM and OpenCourant. A login node without MPI or OpenFOAM only gives warnings in **Run check**; the test job decides.
5. Submit one small run before long jobs. **Edit** changes the settings later, while no run is queued or running.

The same from the command line: `simkivo discover USER@HOST --key-file FILE`, `simkivo test-job CLUSTER`.

**Option C: an existing Kubernetes cluster (administrators)**

Simkivo logs in to a *submission host* over SSH, as it does to a login node, and runs `kubectl` there. Each run is one Kubernetes Job with one pod per node. Nothing of Simkivo stays running in the cluster, and results of earlier runs can be read while no compute node is up.

1. Choose a submission host outside the compute nodes: it needs `kubectl` and must mount the shared file system. Make that file system available to jobs as a ReadWriteMany PersistentVolumeClaim; jobs mount it at the same path as the submission host.
2. Create the account: `kubectl apply -f infra/k8s/simkivo.yaml` makes the namespace `simkivo` and a service account that may only create, start, read and delete jobs, read and delete pods and read volume claims there (and, optionally, read the nodes). Create the claim in the same namespace, and put a kubeconfig with that account's token on the submission host (mode 600). Do not use the cluster administrator's kubeconfig.
3. Build the job image from `infra/k8s/solver-image` (Ubuntu 22.04, OpenFOAM v2606, Open MPI 4.1.2) for the CPU of the nodes and push it to a registry they can pull from. No image is published with Simkivo.
4. On the Clusters page choose **Connect cluster**, enter the submission host and press **Test connection**. If the host also has Slurm or PBS, that one is read first: press **Use Kubernetes**. Enter the kubeconfig's path on that host and press **Read again**: context, namespace, claims, node sizes and missing rights are read from the cluster. Fill in the image and the directory of the shared volume.
5. **Deploy solvers** (wrappers and OpenCourant go to the shared volume), then **Test job**.

Notes:

- **MPI over several nodes** (since 0.7.4): a run with more ranks than **MPI ranks per node** takes several nodes, up to **Nodes per job, at most**. One pod runs on each node, and the first one starts the others' ranks through files in the job directory, so neither sshd in the image nor an MPI operator is needed. The image needs Open MPI 4.1.
  - Clusters connected with 0.7.3: apply `infra/k8s/simkivo.yaml` again (the account gets the right to patch jobs, and a network policy lets only pods of the namespace connect to the jobs), then raise **Nodes per job, at most** with **Edit** and run **Test job**.
  - Kubernetes places pods one by one, so two such runs could each hold a node that the other needs. Simkivo therefore starts them one after the other: the next one when the one before has all its nodes. While Simkivo is stopped, none is started. Jobs over several nodes that other programs create in the namespace are not part of this.
  - The walltime counts from the moment all nodes are there. A run that does not get them within an hour of its first pod ends with that reason.
  - Small cases get slower over several nodes. On two 8-core nodes with 2.5 Gbit/s Ethernet, the crash box took 10 s on one node and 81 s on two. 40 iterations of a motorBike case with 2.4 million cells took 79 s on one node and 43 s on two.
- **CPUs reserved per rank**: Kubernetes counts hardware threads. The form suggests 1.9 on x86-64, so that each rank has nearly a whole core and 8 ranks still fit on an 8-core, 16-thread node next to the node's own pods.
- Pods run as the owner of the job directories, never as root, without capabilities and without access to the Kubernetes API.
- A run that waits shows the scheduler's reason (no free node, image cannot be pulled). A run larger than every node is cancelled.
- The walltime counts from the moment a node takes the pod, the first download of the image included.
- A kubeconfig with `insecure-skip-tls-verify` is refused.

**Option B2: an existing cluster in `clusters.yaml` (also an existing Azure CycleCloud or AWS ParallelCluster)**

1. Copy an entry from the commented examples in `examples/clusters.yaml` into your own registry file and point `SIMKIVO_CLUSTERS` at it. Set the host, user, key, `workdir_root`, `solvers_root`, `modules`, `env` (`OPENFOAM_ROOT`, `SIMKIVO_MPIRUN_FLAGS: ""`), queue and walltime. For cloud clusters, also fill in the `parallelcluster:` or `cyclecloud:` section and, optionally, `price_per_core_hour`.
2. Connect once with `ssh` so that the host key is in `~/.ssh/known_hosts`.
3. Copy the solver wrappers, and install OpenCourant if you need crash simulations (or use **Deploy solvers** on the cluster's card):

   ```bash
   uv run simkivo deploy-solvers CLUSTER --opencourant
   ```

4. Check the cluster:

   ```bash
   uv run simkivo check CLUSTER
   ```

   No line should be `[FAIL]`. The same check is on the dashboard's Clusters page. Then check the compute nodes with `uv run simkivo test-job CLUSTER`.
5. Submit one small run from the dashboard (for example the crash box with default parameters) before running long jobs.

**Option C: an Azure CycleCloud cluster created from the dashboard**

1. Install the Azure CLI on the Simkivo server and run `az login`.
2. On the Clusters page, in the **Azure CycleCloud** box choose **New server**: pick the subscription, name and region. Simkivo runs read-only checks (login, permissions, quota, free names), then shows a priced plan; nothing is created until you approve it. You can tick **Slurm** and/or **OpenPBS** to have those clusters created on it as soon as it is ready; the plan shows their prices too.
3. The server goes into its own resource group, `simkivo-<name>-rg`, with every resource tagged `managed-by=simkivo` and `simkivo-server=<name>`, so it is easy to find in the Azure portal. CycleCloud 8.11 is installed on an Ubuntu VM with a 128 GB OS disk (about 5 minutes).
4. More clusters later: **Slurm cluster** or **OpenPBS cluster** in the same box (or **Add cluster** on the server's row): Slurm or OpenPBS, node OS (Ubuntu 22.04 by default; the Azure HPC images for InfiniBand sizes; AlmaLinux / Rocky for OpenPBS), sizes (`auto` picks AMD v7 sizes first), maximum compute nodes, Spot (default) and idle stop. Compute nodes start only while jobs run. Every plain Ubuntu node installs OpenFOAM v2606 and Open MPI 4.1.2 at first boot (the HPC images keep their own MPI and get no OpenFOAM); MPI jobs span nodes over the compute subnet; the solver wrappers and OpenCourant are deployed when the cluster is up.
5. Optional: **Build node image** on the server bakes OpenFOAM and Open MPI into an Ubuntu 22.04 image (Azure Compute Gallery in the same resource group, about 30 minutes once). Clusters created afterwards boot it, so their nodes start several minutes sooner.
6. **Stop** a cluster you do not need for a while: its nodes go, its scheduler disks (`/sched`, `/shared`: home and job directories) stay and are attached again when you **Start** it (about 5-7 minutes). **Delete** removes the cluster through CycleCloud and then its disks: CycleCloud keeps persistent disks, so Simkivo deletes the ones tagged with that cluster from Azure and says so. Stop the server (it stops its clusters first) when you do not need it; deleting the server deletes its resource group.

**Deploy solvers** on a cluster card copies the solver wrappers again (after updating Simkivo, or for a cluster added by hand) and installs OpenCourant.

**Browser terminal (optional).** With `SIMKIVO_TERMINAL=on` and your login in `SIMKIVO_TERMINAL_USERS` (`local.env`), Azure CycleCloud clusters get a **Terminal** button on their card and on their runs (**Terminal on compute node** while a run is running). It opens a shell in a new browser tab: on the scheduler node, in the run's job directory for a run, over SSH through the CycleCloud VM; nothing new is exposed on the network.
- A terminal opens as the cluster's admin user, who can `sudo` (sessions cannot be told apart by user on the cluster), or as each person's own account (next paragraphs). New clusters start with personal accounts; those created by earlier versions stay on the admin user until an administrator switches them.
- Every session is logged (who, where, when, how it ended) and its input and output are recorded for `SIMKIVO_TERMINAL_RECORD_DAYS` (30) days in `var/terminal/`. You can download your recordings from **Terminal sessions** on the Clusters page (asciicast; play them with `asciinema play`).
- A terminal closes after 30 minutes without input or 8 hours in total. While it is open, its cluster is not stopped for being idle. It also closes within 15 seconds when its user loses access to the cluster.

**Terminals as each person's own account (optional).** An administrator chooses per cluster: **Terminal account** on its card, then **Terminals open as each person's own account**.

On a cluster Simkivo created in Azure, each person presses **Set up my account** once. Simkivo makes them an account without `sudo` on that cluster's nodes (CycleCloud's node users; home in `/shared/home`), named after their login. It takes a minute or two, and the cluster must be running.
- When someone loses access to the cluster, is deleted, or presses **Remove**, or the cluster is switched back, Simkivo closes their account on its nodes, ends their open sessions and background processes, removes their crontab and cancels the jobs they submitted themselves, usually within three minutes. Their files stay, and their Simkivo runs go on (those belong to the shared account). If the CycleCloud VM is stopped, Simkivo tries again until it is running.
- Closing an account blocks its shell, but SSH keys in its home stay. Someone who added a key of their own and can reach the node's private address could still forward ports through it. The nodes have no public address.
- Switching the whole terminal off (`SIMKIVO_TERMINAL`) closes no accounts.
- **Terminal on compute node** goes straight to the node as that person.
- Slurm there has no default partition: name one, such as `sbatch -p htc job.sh` (`sinfo` lists them).

On a cluster you connected yourself (Slurm, PBS, or the submission host of a Kubernetes cluster), the accounts are the site's:
1. Simkivo creates none. Each person enters their login under **Terminal account** and adds the line shown to `~/.ssh/authorized_keys` of that account on the cluster. Simkivo makes one key per person and keeps the private half in `var/terminal/keys/`.
2. **Test connection** logs in and checks that it is the account named. The terminal opens from then on.
- **Terminal on compute node** runs `ssh` from the login node as that person, under the site's rules. Many sites admit only people with a job of their own on the node.

On both:
- Runs are still submitted by the shared account. A terminal opened from a run gives its owner read access to that run's directory through an ACL (`setfacl` on the login node, on a file system that supports it); otherwise it opens in the home directory and says why. To change files, copy them.
- **By design** (it may change in a later version): for this, the shared account's home, and each directory of that account on the way to the run, gets search permission (`--x`) for that person. Names cannot be listed, but a file there that everyone may read can be opened by someone who knows its path. The permission stays after the terminal closes. Keep files that must stay private in the shared account's home readable by that account only (`chmod 600`).
- Before an idle cloud cluster is stopped, its scheduler is asked for jobs: one that people submitted in a terminal keeps it running (held jobs do not).
- Administrators also get **Administrator shell**, the shared account. Each use is in the audit trail.

### 6.3 Start

```bash
scripts/services.sh start        # creates the TLS certificate on first start, then the API and the dashboard
scripts/services.sh status | stop | restart
```

Open `https://<server>:8443` from an allowed client after installing the CA (section 4).

Logs are in `var/api.log` and `var/dashboard.log`. Refused clients are logged too.

## 7. Before exposing it

- [ ] Only the dashboard port (8443, and 8080 if wanted) is reachable from other machines. The API stays on 127.0.0.1.
- [ ] `SIMKIVO_ALLOW` is as narrow as practical.
- [ ] Ollama is not reachable from anywhere except the server.
- [ ] Every user has their own login with a strong password.
- [ ] Cluster keys are dedicated to Simkivo and, on real clusters, protected with an agent or passphrase.
- [ ] `strict_host_key` is `true` for every real cluster.
- [ ] `var/`, `local.env` and your real `clusters.yaml` are backed up and not shared.

Next: run the sample cases in [SAMPLES.md](SAMPLES.md).

Simkivo is designed for a trusted internal network. Do not publish the dashboard directly to the Internet; use a VPN in front of it.
