# simkivo-api

[日本語](README.ja.md)

FastAPI backend. It provides:

- the run lifecycle: build the case → submit → monitor (live progress) → fetch results → KPIs and 3D meshes
- user login, live events (server-sent events)
- the chat agent

```bash
SIMKIVO_CLUSTERS=examples/clusters.yaml SIMKIVO_DATA=var \
SIMKIVO_OLLAMA_URL=http://OLLAMA_HOST:11434 SIMKIVO_LLM_MODEL=qwen3.5:35b-a3b-q4_K_M \
uv run simkivo-api                      # 127.0.0.1:8000
uv run simkivo-api user add NAME        # logins: add | passwd | delete | list
```

Normally it is started together with the dashboard by `scripts/services.sh` (see [docs/SETUP.md](../../docs/SETUP.md)). Data lives in `SIMKIVO_DATA`:

- `simkivo.db`: SQLite, runs, chats and users
- `runs/<id>/`: case and results
- `secret.key`: session signing key

## Chat agent

The LLM works only through tools. Submitting and cancelling stop the loop until the user approves.

| Tool | Purpose | Approval |
|---|---|---|
| `get_product` | Parameter and solver-option schemas, KPI meanings | – |
| `list_runs` | Run list (`query` searches labels) | – |
| `get_run` / `compare_runs` | One run in detail; differences against a baseline run with better / worse judgement | – |
| `check_design` | Validate parameters (merged with `base_run_id`) and quick estimates | – |
| `submit_run` | CAD → mesh → input → submit (only the changes against `base_run_id`) | **Required** |
| `submit_study` | Up to 30 designs (Latin hypercube over given ranges) in one approval | **Required** |
| `rank_runs` | Rank the runs of a study by a KPI, with % change against a baseline and the Pareto-optimal set for two objectives | – |
| `wait_for_runs` | Wait for completion and return KPIs (up to 900 s) | – |
| `cancel_run` | Cancel a run | **Required** |

- Chats are stored in a provider-neutral format with token counts and cost (Ollama: $0).
- Tool arguments are validated against JSON Schema; violations are returned to the model as errors.

### Model evaluation (Apple M5 Max)

Request: "Based on Beads ×2, run a design with 1.8 mm wall thickness on dev-slurm and compare it with the original."

| Model | Flow | Time | Result |
|---|---|---|---|
| **qwen3.5:35b-a3b** (default) | check → approval → submit → wait → compare | 39 s | All values and differences correct |
| qwen3-coder-next | Same | 59 s | Correct; Japanese answers sometimes contain Chinese characters |
| gpt-oss:120b | Reused an existing run with the same name | 20 s | Got percentages wrong before `compare_runs` had a baseline argument; correct since `baseline_run_id` was added |
