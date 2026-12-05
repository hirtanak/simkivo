# simkivo-bench

[English](README.md)

Simkivo の LLM ベンチ（会話型 CAE ベンチマーク）：会話で受けた CAE の依頼を、LLM が Simkivo の Chat のツールで
検証済みの結果まで運べるかを測ります。仕組みとコマンドは [docs/BENCH.ja.md](../../docs/BENCH.ja.md)、
[最初の結果](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark) を参照してください。

- `schema.py`：スイートとケース（`src/simkivo_bench/suites/` の YAML）。製品、出典付きの参照、許容差付きの評価量、
  パターンごとの正しいパラメータ、レビュー済みの日本語・英語の会話。
- `harness.py`：Chat サービスそのものを通した 1 試行（`ChatService.extend` で `report_result` ツールを足す）、
  台本のユーザー役と自動承認。試行ごとに別のユーザーとして動く。
- `judge.py`：アシスタントの質問をケースの事実に対応付ける（Ollama、温度 0、キャッシュ）。
- `checks.py`：6 軸の gate・must・score・should の判定。
- `report.py`：レポートの束 `simkivo-llmbench-report/1` と、英語版・日本語版のレポート（HTML・Markdown・PDF。PDF は `pdf` の追加依存）。
- `estimate.py`：過去の試行からの時間と費用の見積もりと、実績の記録。
- `cli.py`：`simkivo-bench list | oracle | run | status | report`。

```bash
pip install 'simkivo-bench[pdf]'      # PDF には Playwright と、Chrome か Playwright の Chromium が必要
simkivo-bench list
```
