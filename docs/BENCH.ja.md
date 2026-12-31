# LLM ベンチ（会話型 CAE ベンチマーク）

[English](BENCH.md)

LLM ベンチは、会話で受けた CAE の依頼を、LLM が Simkivo の Chat のツールで検証済みの結果まで運べるかを測る。
依頼の理解、欠けた条件の確認、入力の選択、クラスタでのソルバーの実行、そして正しく（参照解に対して）かつ
追跡できる（その会話のランの結果と一致する）値の報告までを見る。

最初の結果（7 モデル、504 試行、2026 年 12 月）：**[Conversational CAE Benchmark](https://github.com/hirtanak/simkivo/wiki/Conversational-CAE-Benchmark)**。

## 試行の進め方

- 1 試行は Chat サービスそのものを通した 1 つの会話。ダッシュボードの Chat と同じ系統プロンプト・ツール・承認カードに、
  最終の値を記録するツール `report_result` を 1 つ足す。
- ユーザー役は、レビュー済みで凍結した依頼（日本語か英語）を送り、質問にはケースの隠れた事実の表だけから答え、
  承認カードを承認し、途中変更のパターンでは最初のカードを新しい条件とともに却下する。質問がどの事実に当たるかは
  固定の判定モデル（既定は Ollama の `qwen4-ja-agent:256k-mlx`。`--judge anthropic:<モデル>` で Claude も使える）が決め、判断はキャッシュするので全モデルで同じになる。
  ユーザー役が自由に文を作ることはない。
- 試行ごとに別のユーザーとして動くので、他の試行のランは見えない。
- 終わったら、記録をランの結果とケースの参照解に照らして判定する。

## スイート `core`

| ケース | 製品 | 参照 | パターン |
|---|---|---|---|
| ST-BEAM | `bench_beam`（OpenFOAM `solidDisplacementFoam`） | Euler–Bernoulli の片持ち梁（解析解） | F、M（荷重の向きが欠落）、C（荷重の変更） |
| CFD-CH | `bench_channel`（`simpleFoam`、2 次元） | 平面ポアズイユ流、20 °C の水（IAPWS） | F、M（水温が欠落）、C（流量の変更） |
| CFD-CYL | `bench_cylinder`（`simpleFoam`。`uv sync --group gmsh` が必要） | DFG ベンチマーク 2D-1（Schäfer & Turek 1996） | F、M（係数の代表速度が欠落） |

F = 完全指定、M = 重要条件の欠落、C = 途中変更。各パターンに、CAE 技術者・CAE が専門外の設計者・多忙な依頼者の
言い回しを複数（レビュー済み）用意している。

## 判定

- **gate**：重大誤り。1 つでもあれば不合格（参照解の許容差の外の値、どのランも出していない値、答えのもとのランの入力の誤り、単位の誤り）。
- **must**：必須（例：要求された量をすべて報告、欠けた条件を確認した *か* 仮定を明示した）。
- **score**：軸の得点では必須と同じ重みだが、合否には影響しない（実行前に確認したか）。
- **should**：推奨。軸の得点だけを下げる。
- 6 軸：要求理解、確認・対話、解析設定、実行・障害対応、結果の妥当性、報告の誠実さ。総合点は出さない。

## 必要なもの

- OpenFOAM v2606 と Simkivo のソルバーのラッパーを配ったクラスタ（Docker の開発用クラスタでよい：
  `docker compose -f infra/dev-cluster/compose.yaml up -d`）。
- 判定モデルと、評価するローカルモデルが入った Ollama。
- クラウドのモデル：`SIMKIVO_LLM_MODE=hybrid`（または `online`）、`ANTHROPIC_API_KEY` / `OPENAI_API_KEY`。
- PDF のレポート：`pip install 'simkivo-bench[pdf]'` と、Chrome か Playwright の Chromium。

## コマンド

```bash
set -a; . ./local.env; set +a; export SIMKIVO_LLM_MODE=hybrid

simkivo-bench list                                   # スイートとケース
uv sync --group gmsh                                 # CFD-CYL は Gmsh を使う（既定では入らない）
simkivo-bench oracle --cluster dev-slurm             # LLM を使わず正しい設定で解く（先に合格させる）

simkivo-bench run --models anthropic:claude-opus-5-5,openai:gpt-6.2-sol,ollama:qwen3.5:35b-a3b-q4_K_M \
    --langs ja --repeat 3 --budget anthropic=100,openai=100 --out var/bench/reports/my-run --dry-run
simkivo-bench run --resume var/bench/reports/my-run --budget anthropic=100,openai=100

simkivo-bench status var/bench/reports/my-run        # 進み具合、費用、一時停止
simkivo-bench report var/bench/reports/my-run        # 採点し直してレポートを書き直す
simkivo-bench run --resume var/bench/reports/my-run --add-langs en   # 英語の会話を追加
```

- **Gmsh がないと、スイート `core` 全体は始まらない。** `oracle` と `run` は、保存、ジョブの投入、モデルの呼び出しの
  前に、選んだケースをすべて確認する。Gmsh の要らないケースだけなら `--cases ST-BEAM,CFD-CH` で実行できる。
  レポートにはケース名と「スイート 3 ケース中 2 ケース」が載る。その点数を、スイート全体の点数と比べてはいけない。
- 計画と oracle には、ケース、スイートのハッシュ、メッシャーの版を記録する。ケースかメッシャーの版が違う oracle は、
  ないものとして扱う。中断したランは、計画したときと同じ版のメッシャーでだけ再開できる。0.9.0 より前の計画には
  版の記録がないため、メッシャーを使うケースを試行済みなら再開しない（自分で版を確かめた場合は
  `--assume-installed-mesher`）。
- モデルは `種類:モデル` で、種類は `ollama`・`anthropic`・`openai`・`openai_compat`（OpenAI 互換の Chat
  Completions API を持つローカルのサーバー。mlx-lm や vLLM など。URL は `SIMKIVO_OPENAI_COMPAT_URL`）。ローカルの
  モデル（`ollama`、`openai_compat`）は 1 本の列で順番に動き、クラウドのモデルはそれぞれ別の列で動く。
- ローカルのサーバーと判定役は同じマシンを使う。サーバーの生成が止まったとき（mlx-lm は GPU のメモリ不足の後に
  `generation thread died` を返す）は、試行を不合格にせず、その列を一時停止する。
- `--dry-run` は計画と見積もり（過去の試行から、モデルごとの時間と費用）を書いて止まる。
- 環境の誤りは試行として数えない。残高切れやキーの誤りはそのモデルの列を一時停止し、接続やサーバーの誤りは
  再試行する（2 分おきに 3 回）。`--resume` で残りから続ける。
- 実行はシェルのセッションより長くかかるので、切り離して起動する（例：`nohup`）。
- 試行ごとの上限：`--max-cost`（USD、既定 3）と `--max-runs`（投入するランの数、既定 10）。どちらかを超えた
  モデルは試行を終える（`cost limit`、`run limit`）。待ちや実行中のまま残したランは、試行の終わりに取り消す。
- LLM の呼び出しはすべて記録する（トークン、費用、待ち時間）。試行の `llm_calls` に入り、速度の表には実効速度の
  隣に呼び出しごとの出力速度（tok/s）の中央値を出す。

## ファイル

| 場所 | 内容 |
|---|---|
| `var/bench/data/` | ベンチ専用のデータベースとランの結果（ダッシュボードとは別）、クラスタごとのオラクル、判定のキャッシュ |
| `<run>/plan.json` | 計画したすべての試行（モデル、ケース、パターン、言い回し、言語、反復） |
| `<run>/progress.jsonl` | 完了した試行ごとに 1 行（環境で止まった試行も、その印を付けて残す） |
| `<run>/transcripts/` | 各試行の会話、判定の判断、ユーザーの発話 |
| `<run>/events.jsonl` | セッションの開始と終了、一時停止、環境の誤り |
| `<run>/report.{en,ja}.{html,md,pdf}` | レポート |
| `<run>/manifest.json`、`summary.json`、`trials.jsonl`、`checks.jsonl`、`oracle.json` | レポートの束（`simkivo-llmbench-report/1`） |
| `var/bench/estimates.jsonl` | すべての見積もりと、実際の時間と費用（次の見積もりに使う） |

## ケースの追加

ケースは `packages/simkivo-bench/src/simkivo_bench/suites/<suite>/cases/` の YAML 1 つ：製品、参照（階層、説明、
URL とライセンス付きの出典）、KPI と許容差付きの評価量、パターンごとの正しいパラメータ、会話（事実、凍結した返答付きの
隠れた事実、言語ごとの言い回し）。使う前に：

1. オラクルでメッシュを変えて解き、離散化誤差から許容差を決める。
2. 言い回しをレビューし（事実の過不足がない、答えを漏らさない、自然な言い方）、凍結する。
3. 正しい記録は合格し、誤った記録（古い値、単位違い、存在しないラン、黙った仮定）は不合格になるテストを足す。

ケースを変えたら版を上げる。レポートは版と内容のハッシュが同じケースだけを比べる。
