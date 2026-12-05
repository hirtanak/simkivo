# simkivo-bench

[日本語](README.ja.md)

The LLM bench of Simkivo (Conversational CAE Benchmark): how well an LLM carries a CAE request from a
conversation to a verified result through the Simkivo chat tools. See [docs/BENCH.md](../../docs/BENCH.md)
for how it works and the commands, and the [first results](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark).

- `schema.py`: suites and cases (YAML under `src/simkivo_bench/suites/`): products, references with sources,
  quantities with tolerances, expected parameters per pattern, reviewed dialogue in Japanese and English.
- `harness.py`: one trial through the real chat service (`ChatService.extend` adds the `report_result` tool),
  a scripted user and automatic approvals; each trial runs as its own user.
- `judge.py`: maps the assistant's questions to the case's facts (Ollama, temperature 0, cached).
- `checks.py`: gate / must / score / should checks on six axes.
- `report.py`: the report bundle `simkivo-llmbench-report/1` and the English and Japanese reports
  (HTML, Markdown, PDF with the `pdf` extra).
- `estimate.py`: time and cost estimates from earlier trials, logged with the actual figures.
- `cli.py`: `simkivo-bench list | oracle | run | status | report`.

```bash
pip install 'simkivo-bench[pdf]'      # PDF reports need Playwright and Chrome or its Chromium
simkivo-bench list
```
