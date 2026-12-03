# simkivo-api

[English](README.md)

FastAPI バックエンド：ランのライフサイクル（構築 → 投入 → 監視 → 結果取得 → KPI・3D メッシュ）、SSE によるイベント配信、Chat エージェント。

```bash
SIMKIVO_CLUSTERS=examples/clusters.yaml SIMKIVO_DATA=var \
SIMKIVO_OLLAMA_URL=http://OLLAMA_HOST:11434 SIMKIVO_LLM_MODEL=qwen3.5:35b-a3b-q4_K_M \
uv run simkivo-api
```

## Chat エージェント

LLM はツール経由でのみランやパラメータを扱う。ジョブの投入とキャンセルは実行前にループを止め、ユーザーの承認を待つ。

| ツール | 内容 | 承認 |
|---|---|---|
| `get_product` | パラメータ・ソルバー設定のスキーマ、KPI の意味 | – |
| `list_runs` | ラン一覧（`query` でラベル検索） | – |
| `get_run` / `compare_runs` | 1件の詳細、基準ラン（`baseline_run_id`）に対する差分と良否の判定 | – |
| `check_design` | パラメータ検証（`base_run_id` との合成）と簡易見積もり（質量、理論平均荷重など） | – |
| `submit_run` | CAD → メッシュ → 入力デッキ → 投入（`base_run_id` に変更点だけを指定） | **必要** |
| `submit_study` | 指定した範囲からラテン超方格法で最大 30 案を作り、1 回の承認でまとめて投入 | **必要** |
| `rank_runs` | スタディのランを KPI で順位付けし、基準に対する変化率と 2 目的のパレート最適を示す | – |
| `wait_for_runs` | 完了まで待ち、KPI を返す（最大 900 秒） | – |
| `cancel_run` | ランのキャンセル | **必要** |

- 会話は `chat_sessions` テーブルに、プロバイダに依存しない形式で保存する。トークン数と費用（Ollama は $0）も記録する。
- プロバイダは `simkivo_llm.create_provider` で生成する。会話ごとにモデルを選べる。Claude API や vLLM は `simkivo_llm/registry.py` に追加すれば使える。
- ローカルモデルは引数スキーマを守らないことがあるため、サーバー側で JSON Schema 検証を行い、違反があればエラーとしてモデルに返す。

### モデル評価（Apple M5 Max）

依頼文：「Beads ×2 をベースに板厚を1.8mmにした案を dev-slurm で計算して、元の案と比較して」

| モデル | 流れ | 時間 | 結果 |
|---|---|---|---|
| **qwen3.5:35b-a3b**（既定） | 事前検証 → 承認 → 投入 → 完了待ち → 比較 | 39 s | 数値と差分がすべて正確 |
| qwen3-coder-next | 同上 | 59 s | 正確。日本語に中国語の漢字が混じることがある |
| gpt-oss:120b | 既存の同名ランを再利用 | 20 s | `compare_runs` に基準ランの引数がなかった頃は差分（%）を誤った。`baseline_run_id` を追加してからは正確 |
