# simkivo-api

[日本語](README.ja.md)

FastAPI backend. It provides:

- the run lifecycle: build the case → submit → monitor (live progress) → fetch results → KPIs and 3D meshes
- user login, API tokens, live events (server-sent events)
- the chat agent, and an MCP server for AI assistants outside the dashboard ([docs/MCP.md](../../docs/MCP.md))
- logs, an audit trail, health checks, backups ([docs/OPERATIONS.md](../../docs/OPERATIONS.md))

```bash
SIMKIVO_CLUSTERS=examples/clusters.yaml SIMKIVO_DATA=var \
SIMKIVO_OLLAMA_URL=http://OLLAMA_HOST:11434 SIMKIVO_LLM_MODEL=qwen4-ja:35b-a3b-iq4xs \
uv run simkivo-api                      # 127.0.0.1:8000
uv run simkivo-api user add NAME        # logins: add | passwd | delete | list
uv run simkivo-api token create NAME    # API tokens: create | list | revoke
uv run simkivo-api backup               # copy the database (safe while it runs)
uv run simkivo-api doctor               # check the installation and the clusters
uv run simkivo-api kpis backfill        # add KPIs that earlier runs lack
uv run simkivo-mcp                      # MCP over stdio, relayed to a server (SIMKIVO_URL, SIMKIVO_TOKEN)
```

Normally it is started together with the dashboard by `scripts/services.sh` (see [docs/SETUP.md](../../docs/SETUP.md)). Data lives in `SIMKIVO_DATA`:

- `simkivo.db`: SQLite, runs, studies, chats and users; the schema is upgraded at start (Alembic, a copy is kept as `simkivo.db.bak-<revision>`; `simkivo-api db current | upgrade | history`)
- `runs/<id>/`: case and results
- `secret.key`: session signing key
- `log/`: JSON Lines logs (`api`, `access`, `llm`, `cloud`, `audit`)
- `backup/`: database backups

## Chat agent

The LLM works only through tools. Submitting, restarting and cancelling stop the loop until the user approves. A chat opened from a study works in that study.

| Tool | Purpose | Approval |
|---|---|---|
| `get_product` | Parameter and solver-option schemas, KPI meanings | – |
| `list_runs` | Run list (`query` searches labels) | – |
| `get_run` / `compare_runs` | One run in detail; differences against a baseline run with better / worse judgement | – |
| `check_design` | Validate parameters (merged with `base_run_id`) and quick estimates | – |
| `submit_run` | CAD → mesh → input → submit (only the changes against `base_run_id`) | **Required** |
| `submit_study` | A new study and its first trial (up to 30 designs) in one approval | **Required** |
| `list_studies` / `get_study` | Studies with objectives, budget, trials and best designs | – |
| `create_study` | A study (product, objectives, optional budget and constraints on result KPIs) without runs | – |
| `set_study_constraints` | Replace a study's constraints on result KPIs (e.g. `max_stress_mpa <= 200`) | – |
| `create_trial` | A trial of a study: DOE, hand-picked designs, or a refinement around a parent trial's best designs; checked against the study's budget | **Required** |
| `rank_runs` | Rank the runs of a study (or trial) by a KPI, with % change and a better / worse verdict against the baseline and the Pareto-optimal set for two objectives | – |
| `restart_run` | Retry a finished run, or resume it from its last checkpoint (restartable products), optionally with a longer wall-clock limit | **Required** |
| `wait_for_runs` | Wait for completion and return KPIs (up to 900 s) | – |
| `cancel_run` | Cancel a run | **Required** |

- Chats are stored in a provider-neutral format with token counts and cost (Ollama: $0). Each chat is bound to one provider; `SIMKIVO_LLM_MODE` (offline / online / hybrid) decides which providers exist.
- Tool arguments are validated against JSON Schema; violations are returned to the model as errors.

### Model evaluation (Apple M5 Max)

Request: "Based on Beads ×2, run a design with 1.8 mm wall thickness on dev-slurm and compare it with the original."

| Model | Flow | Time | Result |
|---|---|---|---|
| **qwen3.5:35b-a3b** (default) | check → approval → submit → wait → compare | 39 s | All values and differences correct |
| qwen3-coder-next | Same | 59 s | Correct; Japanese answers sometimes contain Chinese characters |
| gpt-oss:120b | Reused an existing run with the same name | 20 s | Got percentages wrong before `compare_runs` had a baseline argument; correct since `baseline_run_id` was added |
