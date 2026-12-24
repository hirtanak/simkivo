# API トークンと MCP サーバー

[English](MCP.md)

Simkivo 0.4.1 では、ダッシュボードの外のスクリプトや AI アシスタントから Simkivo を使えます。

- **API トークン**：スクリプト、CI、MCP クライアントが REST API を使うための認証です。
- **MCP サーバー**（Model Context Protocol、`/api/mcp`）：Claude Code、Claude Desktop などの MCP クライアントに、ダッシュボードの Chat のアシスタントと同じツールを渡します。ランやスタディを読む、設計を確認する、ランを提案する、ができます。

**クラスタの作業を始めたり止めたりする操作は、外からは実行されません。** ランの投入・再投入・キャンセルの要求はダッシュボードの承認カードになり、そこで承認したときだけ実行されます。

## API トークン

ダッシュボードの **API tokens** 画面（上部のリンク）で作るか、サーバーで CLI を使います。

```sh
uv run simkivo-api token create alice --name ci --scopes read --days 30
uv run simkivo-api token list [alice]
uv run simkivo-api token revoke <id>
```

トークン（`skv_<id>_<secret>`）は一度だけ表示されます。保存されるのはハッシュだけです。ヘッダで送ります。

```sh
curl --cacert var/tls/ca.crt -H "Authorization: Bearer $SIMKIVO_TOKEN" https://<server>:8443/api/runs
```

| scope | できること |
|---|---|
| `read` | GET の要求。MCP の読み取りツールとリソース |
| `write` | それ以外の要求も（CSRF ヘッダは不要）。MCP では、承認のためのランの提案と空のスタディの作成 |
| `admin` | 管理者の API（`/api/admin/...`）。作れるのは管理者だけで、本人が管理者でなくなると使えなくなる |

- トークンはそのユーザーとして動きます。そのユーザーに許されたものだけを見たり変えたりでき、それ以上はできません。
- 有効期限は既定で 90 日です（上限は `SIMKIVO_TOKEN_MAX_DAYS`、365 日）。1 分あたり `SIMKIVO_TOKEN_RATE` 回（120）までです。
- トークンでは、トークンの作成、承認カードの承認・却下、ブラウザのターミナル、ログインはできません。
- 失効はすぐに効きます。管理者は全員のトークンを見て失効できます（`/api/admin/tokens`）。
- トークンで行った変更は、監査ログに `via: token`（または `mcp`）で残ります。

REST API の説明は `https://<server>:8443/api/docs`（Swagger UI、ログイン中のみ。**Authorize** にトークンを入れられます）と `/api/openapi.json` にあります。`SIMKIVO_API_DOCS=0` で両方とも無効になります。

## MCP サーバー

- エンドポイント：`https://<server>:8443/api/mcp`（Streamable HTTP のステートレスな実装。POST 1 回で JSON-RPC のメッセージ 1 つかバッチを送り、JSON で答える。GET には 405 を返す）
- プロトコルの版：2025-11-25、2025-06-18、2025-03-26
- 認証：API トークン（`Authorization: Bearer ...`）。別のオリジンのブラウザのページからの要求は拒否します。
- 接続元：ブラウザと同じく、クライアントの端末が `SIMKIVO_ALLOW` に入っていて、ダッシュボードの CA（`var/tls/ca.crt`）を信頼している必要があります。

### クライアントの接続

**Claude Code**（HTTP）：

```sh
export NODE_EXTRA_CA_CERTS=/path/to/ca.crt   # ダッシュボードの CA（サーバーの var/tls/ca.crt）
claude mcp add --transport http simkivo https://<server>:8443/api/mcp \
  --header "Authorization: Bearer skv_..."
```

**ローカル（stdio）のサーバーしか起動できないクライアント**：`simkivo-mcp` が標準入出力をサーバーに中継します。Python の標準ライブラリだけを使うので、Simkivo を入れるか、`services/api/src/simkivo_api/mcp_stdio.py` をコピーして `python3` で動かせます。

```json
{
  "mcpServers": {
    "simkivo": {
      "command": "simkivo-mcp",
      "env": {
        "SIMKIVO_URL": "https://<server>:8443",
        "SIMKIVO_TOKEN": "skv_...",
        "SIMKIVO_CA": "/path/to/ca.crt"
      }
    }
  }
}
```

`--insecure` を付けると証明書を確認しません（試験環境だけで使ってください）。

### ツール

| ツール | scope | 内容 |
|---|---|---|
| `list_studies`、`get_study`、`list_runs`、`get_run`、`compare_runs`、`rank_runs`、`get_product`、`check_design` | read | Chat のアシスタントと同じ |
| `screen_surrogate`、`predict_designs`、`predict_field`、`get_surrogate` | read | スタディのサロゲートによる予測（多数の設計の KPI。設計の表面の圧力を、表面のグループごとの抗力にまとめたもの）と、サロゲートの状態 |
| `train_surrogate` | write | スタディの KPI または表面の場のサロゲートを学習する（クラスタの時間は使わない。ニューラルなものは、設定があれば GPU ホストで） |
| `wait_for_runs` | read | ランの終了を待つ。1 回の呼び出しで最大 120 秒（続きはもう一度呼ぶ） |
| `list_run_files` | read | クラスタから取り込んだランの結果ファイル（ログ、履歴、図）の一覧 |
| `read_run_file` | read | テキストの結果ファイルの末尾、正規表現に合う行、または行の範囲 |
| `view_run_image` | read | PNG・JPEG の結果ファイルを MCP の画像として返す |
| `create_study` | write | 空のスタディを作る（クラスタの時間は使わない） |
| `set_study_constraints` | write | スタディの結果 KPI の制約（応力 ≤ 200 MPa など）を置き換える（クラスタの時間は使わない） |
| `submit_run`、`submit_study`、`create_trial`、`restart_run`、`cancel_run` | write | 操作を**提案する**。`status: pending_approval`、`approval_id`、承認する画面へのリンク、ダッシュボードと同じプレビューを返す |
| `get_approval` | write | 提案の状態：`pending_approval`、`approved`（結果付き。ランの ID など）、`rejected`（却下の理由付き）、`failed`、`not_found` |

リソース：`simkivo://studies`、`simkivo://runs`、`simkivo://study/{id}`、`simkivo://run/{id}`、`simkivo://run/{id}/log`、`simkivo://run/{id}/series`。プロンプト：`design_study`（product、goal、cluster）、`compare_report`（study_id か run_ids）。

### クライアントの要求を承認する

トークンごとに、ダッシュボードに **MCP: \<トークン名\>** という会話ができます。提案はそこに承認カードとして出ます（会話の一覧では ● が付きます）。**Approve** で実行し、結果を残します。クライアントは `get_approval` で読みます。**Reject** では理由を入力でき（任意）、クライアントに返ります。1 つのトークンで待てる提案は 1 件だけで、待っている間の次の提案は、決まるまで待つようにクライアントに返します。この会話にはメッセージを送れません。会話を消してもトークンには影響しません。

## 記録されるもの

MCP のツールの呼び出しはすべて監査ログに残ります（`mcp.tool`、引数付き）。承認後に実行された操作も残ります（`chat.tool.submit_run` など、`via: mcp`）。アクセスログには、トークンのユーザーと共に各要求が残ります。トークンの値はログに残りません。
