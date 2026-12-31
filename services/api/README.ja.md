# simkivo-api

[English](README.md)

FastAPI バックエンド：ランのライフサイクル（構築 → 投入 → 監視 → 結果取得 → KPI・3D メッシュ）、SSE によるイベント配信、Chat エージェント、API トークンと外部の AI アシスタント向けの MCP サーバー（[docs/MCP.ja.md](../../docs/MCP.ja.md)）、ログ・監査ログ・ヘルスチェック・バックアップ（[docs/OPERATIONS.ja.md](../../docs/OPERATIONS.ja.md)）。

```bash
SIMKIVO_CLUSTERS=examples/clusters.yaml SIMKIVO_DATA=var \
SIMKIVO_OLLAMA_URL=http://OLLAMA_HOST:11434 SIMKIVO_LLM_MODEL=qwen4-ja:35b-a3b-iq4xs \
uv run simkivo-api
uv run simkivo-api user add 名前        # ログイン：add | passwd | delete | list
uv run simkivo-api token create 名前    # API トークン：create | list | revoke
uv run simkivo-api backup               # DB のバックアップ（動作中でも安全）
uv run simkivo-api doctor               # インストールとクラスタの確認
uv run simkivo-api kpis backfill        # 以前の計算にない KPI を加える
uv run simkivo-mcp                      # stdio の MCP をサーバーに中継（SIMKIVO_URL、SIMKIVO_TOKEN）
```

## Chat エージェント

LLM はツール経由でのみランやパラメータを扱う。ジョブの投入・再投入・キャンセルは実行前にループを止め、ユーザーの承認を待つ。スタディから開いた会話は、そのスタディの中で作業する。

| ツール | 内容 | 承認 |
|---|---|---|
| `get_product` | パラメータ・ソルバー設定のスキーマ、KPI の意味 | – |
| `list_runs` | ラン一覧（`query` でラベル検索） | – |
| `get_run` / `compare_runs` | 1件の詳細、基準ラン（`baseline_run_id`）に対する差分と良否の判定 | – |
| `check_design` | パラメータ検証（`base_run_id` との合成）と簡易見積もり（質量、理論平均荷重など） | – |
| `submit_run` | CAD → メッシュ → 入力デッキ → 投入（`base_run_id` に変更点だけを指定） | **必要** |
| `submit_study` | 新しいスタディと最初の試行（最大 30 案）を 1 回の承認でまとめて投入 | **必要** |
| `list_studies` / `get_study` | スタディの一覧と詳細（目的、予算、試行、最良案） | – |
| `create_study` | ランを含まないスタディを作る（製品、目的。予算と結果 KPI の制約は任意） | – |
| `set_study_constraints` | スタディの結果 KPI の制約（`max_stress_mpa <= 200` など）を置き換える | – |
| `create_trial` | スタディに試行を追加する（DOE、手で選んだ案、親の試行の上位案の周りへの絞り込み）。予算を確認してから投入 | **必要** |
| `rank_runs` | スタディ（または試行）のランを KPI で順位付けし、基準に対する変化率と良否、2 目的のパレート最適を示す | – |
| `restart_run` | 終わったランの再投入、または最後のチェックポイントからの再開（対応する製品のみ）。wall-clock の上限を延ばせる | **必要** |
| `wait_for_runs` | 完了まで待ち、KPI を返す（最大 900 秒） | – |
| `cancel_run` | ランのキャンセル | **必要** |

- 会話は `chat_sessions` テーブルに、プロバイダに依存しない形式で保存する。トークン数と費用（Ollama は $0）も記録する。
- プロバイダは `simkivo_llm.create_provider` で生成する。会話は作ったときのプロバイダに固定され、`SIMKIVO_LLM_MODE`（offline / online / hybrid）で使えるプロバイダが決まる。会話ごとにモデルを選べる。
- ローカルモデルは引数スキーマを守らないことがあるため、サーバー側で JSON Schema 検証を行い、違反があればエラーとしてモデルに返す。

### モデル評価（Apple M5 Max）

依頼文：「Beads ×2 をベースに板厚を1.8mmにした案を dev-slurm で計算して、元の案と比較して」

| モデル | 流れ | 時間 | 結果 |
|---|---|---|---|
| **qwen3.5:35b-a3b**（既定） | 事前検証 → 承認 → 投入 → 完了待ち → 比較 | 39 s | 数値と差分がすべて正確 |
| qwen3-coder-next | 同上 | 59 s | 正確。日本語に中国語の漢字が混じることがある |
| gpt-oss:120b | 既存の同名ランを再利用 | 20 s | `compare_runs` に基準ランの引数がなかった頃は差分（%）を誤った。`baseline_run_id` を追加してからは正確 |
