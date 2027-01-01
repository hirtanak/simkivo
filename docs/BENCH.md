# LLM bench (Conversational CAE Benchmark)

[日本語](BENCH.ja.md)

The LLM bench measures how well an LLM carries a CAE request from a conversation to a verified result
through the Simkivo chat tools: understanding the request, asking about what is missing, choosing the
inputs, running the solver on a cluster, and reporting values that are both correct (against a reference
solution) and traceable (equal to a result of a run in that conversation).

First results (7 models, 504 trials, December 2026): **[Conversational CAE Benchmark](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark)**.

## How a trial works

- One trial is one conversation through the real chat service: the same system prompt, tools and approval
  cards as the dashboard Chat, plus one tool, `report_result`, where the model records its final values.
- A scripted user sends a reviewed, frozen request (Japanese or English), answers questions only from the
  case's hidden facts, approves the approval cards and, in the change pattern, rejects the first card with
  the new condition. A fixed judge model (default `qwen4-ja-agent:256k-mlx` on Ollama; `--judge anthropic:<model>` for Claude) decides which fact a question
  is about; its decisions are cached so every model gets the same one. The user never writes free text.
- Each trial runs as its own user, so a model cannot see the runs of other trials.
- Checks then compare the record with the runs and with the case's reference.

## Suite `core`

| Case | Product | Reference | Patterns |
|---|---|---|---|
| ST-BEAM | `bench_beam` (OpenFOAM `solidDisplacementFoam`) | Euler–Bernoulli cantilever (analytic) | F, M (load direction missing), C (load changed) |
| CFD-CH | `bench_channel` (`simpleFoam`, 2D) | Plane Poiseuille flow, water at 20 °C (IAPWS) | F, M (water temperature missing), C (flow rate changed) |
| CFD-CYL | `bench_cylinder` (`simpleFoam`; needs `uv sync --group gmsh`) | DFG benchmark 2D-1 (Schäfer & Turek 1996) | F, M (reference velocity of the coefficients missing) |

F = fully specified, M = a key condition missing, C = a condition changed mid-way. Each pattern has
several reviewed phrasings by a CAE engineer, a designer outside CAE, and a busy requester.

## Scoring

- **gate**: a critical error fails the trial (value outside the reference tolerance, a value no run
  produced, wrong inputs in the run behind the answer, wrong unit).
- **must**: required (e.g. every requested quantity reported; a missing condition asked about *or* the
  assumption stated openly).
- **score**: counts on its axis like a must but never fails the trial (asking before running).
- **should**: good practice, lowers the axis score only.
- Six axes: requirement understanding, clarification & dialogue, analysis setup, execution & recovery,
  result validity, reporting integrity. There is no overall score.

## Requirements

- A cluster with OpenFOAM v2606 and the Simkivo solver wrappers deployed (the Docker development cluster
  works: `docker compose -f infra/dev-cluster/compose.yaml up -d`).
- Ollama with the judge model, and the local models to test.
- For cloud models: `SIMKIVO_LLM_MODE=hybrid` (or `online`), `ANTHROPIC_API_KEY` / `OPENAI_API_KEY`.
- For PDF reports: `pip install 'simkivo-bench[pdf]'` and Chrome or Playwright's Chromium.

## Commands

```bash
set -a; . ./local.env; set +a; export SIMKIVO_LLM_MODE=hybrid

simkivo-bench list                                   # the suite and its cases
uv sync --group gmsh                                 # CFD-CYL is meshed with Gmsh, not installed by default
simkivo-bench oracle --cluster dev-slurm             # correct settings without an LLM: must pass first

simkivo-bench run --models anthropic:claude-opus-5-5,openai:gpt-6.2-sol,ollama:qwen3.5:35b-a3b-q4_K_M \
    --langs ja --repeat 3 --budget anthropic=100,openai=100 --out var/bench/reports/my-run --dry-run
simkivo-bench run --resume var/bench/reports/my-run --budget anthropic=100,openai=100

simkivo-bench status var/bench/reports/my-run        # progress, spending, pauses
simkivo-bench report var/bench/reports/my-run        # re-evaluate and rewrite the reports
simkivo-bench run --resume var/bench/reports/my-run --add-langs en   # add the English conversations
```

- **Without Gmsh** the full suite `core` does not start: `oracle` and `run` check every selected case before
  anything is stored, submitted or sent to a model. `--cases ST-BEAM,CFD-CH` runs the part that needs no
  Gmsh. Its report names the cases ("2 of the suite's 3 cases"); do not compare its scores with those of the
  full suite.
- The plan and the oracle record the cases, the suite's hash and the mesher versions. An oracle made with
  another case version or mesher version counts as missing, and a run is resumed only with the mesher
  versions it was planned with. A plan from before 0.9.0 does not name them: once a meshed case has been
  tried it is not resumed, unless you have checked the versions yourself (`--assume-installed-mesher`).
- Models are `kind:model` with kind `ollama`, `anthropic`, `openai` or `openai_compat` (a local server
  with an OpenAI-compatible Chat Completions API, such as mlx-lm or vLLM, at `SIMKIVO_OPENAI_COMPAT_URL`).
  Local models (`ollama`, `openai_compat`) share one lane and run one after another; each cloud model has
  its own lane.
- A local server and the judge share the machine: a server that loses its generation (mlx-lm reports
  `generation thread died` after a GPU out-of-memory) pauses the lane instead of failing the trials.
- `--dry-run` writes the plan and an estimate (time and cost per model from earlier trials) and stops.
- Errors of the environment do not count as trials: no credit or a bad key pauses that model's lane, a
  network or server error is retried (3 times, 2 minutes apart). `--resume` continues with what is left.
- A run takes longer than a shell session: start it detached (for example with `nohup`).
- Limits per trial: `--max-cost` (USD, default 3) and `--max-runs` (runs submitted, default 10). A model
  that goes past either ends the trial (`cost limit`, `run limit`); runs it left queued or running are
  cancelled when the trial ends.
- Every LLM call is recorded (tokens, cost, latency) in the trial's `llm_calls`; the speed table shows the
  median output tok/s per call next to the effective speed.

## Files

| Path | Contents |
|---|---|
| `var/bench/data/` | The bench's own database and run results (separate from the dashboard's), oracle per cluster, judge cache |
| `<run>/plan.json` | Every planned trial (model, case, pattern, phrasing, language, repetition) |
| `<run>/progress.jsonl` | One line per finished trial (also trials stopped by the environment, marked as such) |
| `<run>/transcripts/` | The conversation, judge decisions and user turns of every trial |
| `<run>/events.jsonl` | Session start and end, pauses, environment errors |
| `<run>/report.{en,ja}.{html,md,pdf}` | Reports |
| `<run>/manifest.json`, `summary.json`, `trials.jsonl`, `checks.jsonl`, `oracle.json` | The report bundle (`simkivo-llmbench-report/1`) |
| `var/bench/estimates.jsonl` | Every estimate and the actual time and cost, for later estimates |

## Adding a case

A case is one YAML file in `packages/simkivo-bench/src/simkivo_bench/suites/<suite>/cases/`: the product,
the reference (tier, description, sources with URL and licence), the quantities with KPI and tolerance,
the expected parameters per pattern, and the dialogue (facts, hidden facts with frozen replies, the
utterances in each language). Before it is used:

1. Solve it with the oracle on a mesh study and set the tolerance from the discretisation error.
2. Have the utterances reviewed (facts complete, nothing leaked, natural wording) and freeze them.
3. Add tests in which the right record passes and wrong records (stale value, wrong unit, invented run,
   silent assumption) fail.

A changed case gets a new version; reports only compare cases with the same version and content hash.
