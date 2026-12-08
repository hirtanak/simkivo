# 運用：ログ、syslog への転送、監査、ヘルスチェック、バックアップ、doctor

[English](OPERATIONS.md)

## ログ

API は JSON Lines（1 行に JSON オブジェクト 1 つ）を `var/log/`（`SIMKIVO_LOG_DIR`）に、種類ごとのファイルで書きます。UTC の 0 時にローテーションします。ファイルとディレクトリは所有者だけが読めます。

| ファイル | 内容 | 保持（日） |
|---|---|---|
| `api.jsonl` | アプリケーション：警告、スタックトレース付きのエラー、起動と停止 | 14 |
| `access.jsonl` | HTTP の要求：メソッド、パス、ルート、状態、所要時間、ユーザー、経路。ダッシュボードが繰り返す GET（一覧、ライブの状態）の成功は DEBUG で、既定のレベルでは出さない | 7 |
| `llm.jsonl` | LLM の呼び出しごと：ユーザー、会話、プロバイダ、モデル、トークン数、費用、待ち時間、呼んだツール | 30 |
| `cloud.jsonl` | クラウドの操作（作成、起動、停止、削除、ソルバーの配布）：各ステップ、結果、所要時間 | 90 |
| `audit.jsonl` | 監査ログ（DB にも残す。下を参照） | `SIMKIVO_AUDIT_RETENTION_DAYS`（365） |

各行には `ts`（UTC、ミリ秒まで）、`level`、`logger`、`event`（`http.request`、`llm.call`、`cloud.step`、`run.cancel` などの決まった名前）、`msg`、続いて要求の文脈 `request_id`、`actor`、`via`（`web`、`token`、`mcp`、`chat`、`cli`）、`client`、その後にイベントごとの項目が入ります。例外のときは `error.type`、`error.message`、`error.stack` が付きます。

```json
{"ts": "2026-12-08T01:19:22.695Z", "level": "INFO", "logger": "simkivo.access", "event": "http.request",
 "msg": "POST /api/mcp 200 3 ms", "request_id": "05efccba11764871", "actor": "alice", "via": "mcp",
 "client": "192.0.2.10", "method": "POST", "path": "/api/mcp", "route": "/api/mcp", "status": 200, "duration_ms": 3}
```

- **要求 ID**：要求ごとに ID を付け（呼び出し元の `X-Request-ID` があればそれを使う）、応答の `X-Request-ID` ヘッダで返し、その要求に関わるすべての行に書きます。問題を報告するときはこの ID を添えてください。
- **秘密情報はマスクします**：パスワード、トークン、シークレット、Cookie、鍵、authorization のような名前の項目と、Bearer トークン、Simkivo のトークン（`skv_...`）、API キー、JWT のような値です。すべての行に適用します。
- **会話の本文はログに残しません**：`llm.jsonl` に残すのは数だけです。`SIMKIVO_LOG_LLM_CONTENT=1` にすると、最後のユーザーのメッセージと応答（それぞれ先頭 4000 文字）も残します。調査のとき以外はオフにしてください。
- コンソール（`scripts/services.sh` で起動したときは `var/api.log`）には、警告とエラーだけをテキスト形式で出します。起動の失敗はここに残ります。

| 設定 | 既定 | 意味 |
|---|---|---|
| `SIMKIVO_LOG_LEVEL` | `INFO` | ログファイルのレベル（`DEBUG` にすると繰り返しの GET も出す） |
| `SIMKIVO_LOG_DIR` | `$SIMKIVO_DATA/log` | ファイルの置き場所 |
| `SIMKIVO_LOG_FILES` | `1` | `0`：ファイルに出さず、すべてコンソールに出す |
| `SIMKIVO_LOG_FORMAT` | `text` | コンソールの形式：`text` か `json`（標準出力をログ収集に渡す場合） |
| `SIMKIVO_LOG_CONSOLE_LEVEL` | `WARNING`（ファイルなしのときは `SIMKIVO_LOG_LEVEL`） | コンソールのレベル |
| `SIMKIVO_LOG_LLM_CONTENT` | `0` | プロンプトと応答をログに残す |

読み方：`jq` で 1 行ずつ扱えます。例：`jq 'select(.status >= 500)' var/log/access.jsonl`、`grep <要求 ID> var/log/*.jsonl`

## syslog への転送（rsyslog、VictoriaLogs）

API はログを syslog のサーバー（たとえば VictoriaLogs に保存する rsyslog）にも送れます。`var/log/` のファイルはこれまでどおり書きます。

| 設定 | 既定 | 意味 |
|---|---|---|
| `SIMKIVO_LOG_SYSLOG` | –（送らない） | `tcp://host:port`（推奨）か `udp://host:port` |
| `SIMKIVO_LOG_SYSLOG_KINDS` | `api,llm,cloud,audit` | 送るログの種類。すべての要求も送るなら `access` を足す |
| `SIMKIVO_LOG_SYSLOG_FACILITY` | `local0` | `local0`〜`local7`、`user`、`daemon`、`auth`、`authpriv`、`syslog`、`kern` |
| `SIMKIVO_LOG_SYSLOG_APPNAME` | `simkivo` | メッセージの APP-NAME |
| `SIMKIVO_LOG_SYSLOG_HOSTNAME` | このホストの名前 | メッセージの HOSTNAME |

1 件が 1 つの RFC 5424 のメッセージになります。重大度はレベルから決め、時刻は UTC でミリ秒まで、MSGID はログの種類（`api`、`llm`、`cloud`、`audit`、`access`）、本文はファイルと同じマスク済みの JSON です。TCP では octet counting（RFC 6587）で区切ります。rsyslog の `imtcp` は既定でこれを読めます。UDP では 65000 バイトを超えるメッセージは捨てます。

送信で API が遅くなることはありません。記録はキューに入れ、別のスレッドが送ります。受け側に届かない間は捨て（ファイルには残る）、つながったら捨てた件数を記録します（`event: syslog.dropped`）。受け側が接続を閉じたことは次の送信の前に気づくので、rsyslog を再起動しても、送れたと数えた記録が消えることはありません。`simkivo-api doctor` で、TCP の受け側が接続を受け付けるかを確認できます。平文の TCP は LAN の中で使う前提です。TLS が必要なら、同じホストの rsyslog に送り、そこから TLS で転送してください。

**rsyslog → VictoriaLogs**：rsyslog 側の設定は [`infra/logging/rsyslog/simkivo.conf`](../infra/logging/rsyslog/simkivo.conf) です。APP-NAME が `simkivo` のメッセージを受け取り、JSON を解析し（`mmjsonparse`）、`host`、`kind`、`app` を足し、JSON Lines にまとめて VictoriaLogs に送ります（`omhttp` で `/insert/jsonline` へ。本文は `msg`、時刻は `ts`、ストリームは `app,host,kind`）。これで、すべての項目を検索できます。LogsQL の例：

```
kind:audit outcome:denied                    # 拒否された操作と失敗したログイン
event:run.cancel actor:alice
request_id:05efccba11764871                  # 1 つの要求に関わるすべて
kind:llm | stats by (model) sum(cost_usd)    # モデルごとの LLM の費用
```

VictoriaLogs が止まっている間は、rsyslog がメモリに 10 万件まで溜め、戻ったら送ります。rsyslog には `omhttp` と `mmjsonparse` のモジュールが必要です（Alpine では `rsyslog-http`、`rsyslog-mmjsonparse`。rsyslog 8.2410 と VictoriaLogs v1.55.0 で確認）。`server` と `serverport` を自分の VictoriaLogs に合わせてください。

1 台で試すなら、[`infra/logging/compose.yaml`](../infra/logging/compose.yaml) で両方を起動できます。

```sh
docker compose -f infra/logging/compose.yaml up -d --build
# local.env：SIMKIVO_LOG_SYSLOG=tcp://127.0.0.1:5514
scripts/services.sh restart
# http://127.0.0.1:9428/select/vmui/ で kind:audit を検索
```

## 監査ログ

誰が、いつ、どの経路で何をし、どうなったか。管理者は **Audit** 画面（ユーザー、操作、結果、日付で絞り込み、CSV で保存）か `GET /api/admin/audit?actor=&action=&outcome=&since=&until=&limit=&format=csv` で見られます。

記録するもの：

- API を通したすべての変更：ラン（作成、キャンセル、再投入、削除）、スタディ（作成、変更、共有、削除）、試行、会話（作成、共有、削除、承認カードの承認・却下）、クラスタ、クラウドのサーバーとクラスタ、ブラウザのターミナル、役割、API トークン。HTTP の状態も残すので、拒否された操作も残ります（`denied`）
- ログイン（成功と失敗。失敗は試したユーザー名付き）。パスワードとシングルサインオン
- Chat のアシスタントが承認後に実行した操作（`chat.tool.<ツール>`、`via: chat`。MCP クライアントの要求なら `mcp`）。引数と、作られた ID 付き
- MCP のツールの呼び出し（`mcp.tool`）
- ユーザーとトークンを変える CLI の操作と、バックアップ（`via: cli`）

読み取りは記録しません。`SIMKIVO_AUDIT_RETENTION_DAYS`（365）日より古い記録は、起動時と 1 日 1 回消します。`audit.jsonl` も同じ日数だけ残します。

## ヘルスチェック

| エンドポイント | ログイン | 応答 |
|---|---|---|
| `GET /api/healthz` | 不要 | プロセスが動いていれば `{"ok": true, "version": ...}` |
| `GET /api/readyz` | 不要（ログイン中は詳細も） | `ready`、`degraded`、`not_ready`（503）。not ready になるのは DB とデータディレクトリの空き容量だけで、クラスタ（SSH、ソルバーのラッパー）と LLM プロバイダは degraded にするだけ。停止中のクラウドのクラスタは起こさない。30 秒キャッシュする |

`scripts/services.sh status` に API の状態を表示します。

## バックアップ

```sh
uv run simkivo-api backup [--dir DIR] [--keep N]
```

SQLite の online backup（サーバーが動いていても安全）で DB を `var/backup/simkivo-YYYYmmdd-HHMMSS.db`（所有者だけが読める）に写し、新しいものを `N` 個残します。API も `SIMKIVO_BACKUP_INTERVAL_HOURS`（24、`0` で無効）ごとに取り、`SIMKIVO_BACKUP_KEEP`（14）個残します。`SIMKIVO_BACKUP_DIR` で置き場所を変えられます。別のディスクにするのがよいです。

含まないもの：`var/secret.key`（失うと全員がログインし直す。トークンはそのまま使える）、`var/runs/`（結果）、`var/cloud/`（クラウドのサーバーの鍵）、`var/tls/`。これらは別にバックアップしてください。

戻し方：API を止め（`scripts/services.sh stop`）、バックアップを `var/simkivo.db` に上書きし、起動します。古い版のバックアップは、API の起動時に更新されます。

## doctor

```sh
uv run simkivo-api doctor [--json] [--no-clusters] [--solvers solvers/]
```

インストールを確認し、OK / WARN / FAIL と直し方を表示します。Python、データディレクトリ、`secret.key` と `local.env` の権限、DB とマイグレーション、空き容量、ログディレクトリ、最新のバックアップの新しさ、ダッシュボードの証明書の期限、LLM のモードとキーの有無（値は出さない）、Ollama の応答、シングルサインオン、クラスタごとの SSH と、配ったソルバーのラッパーがリポジトリのものと同じか（0.4.1 から `simkivo deploy-solvers` と **Deploy solvers** が指紋を書く）を調べます。FAIL があれば終了コード 1 で終わります。サーバーと同じように `local.env` を読み込んだ状態で、リポジトリのルートで実行してください。
