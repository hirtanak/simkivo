# 運用：ログ、保存先への送信、監査、ヘルスチェック、バックアップ、doctor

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

ログを保存先に送っている間（下を参照）は、どのファイルも `SIMKIVO_LOG_LOCAL_DAYS`（7）日だけ残します。

各行には `ts`（UTC、ミリ秒まで）、`log_id`、`app`、`host`、`kind`、`level`、`logger`、`event`（`http.request`、`llm.call`、`cloud.step`、`run.cancel` などの決まった名前）、`msg`、続いて要求の文脈 `request_id`、`actor`、`via`（`web`、`token`、`mcp`、`chat`、`cli`）、`client`、その後にイベントごとの項目が入ります。例外のときは `error.type`、`error.message`、`error.stack` が付きます。

```json
{"ts": "2026-12-08T01:19:22.695Z", "log_id": "19afc1d2a37-5f0c2e81b4a9", "app": "simkivo", "host": "simkivo-server",
 "kind": "access", "level": "INFO", "logger": "simkivo.access", "event": "http.request",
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

## ログの保存先への送信（Vector か syslog → VictoriaLogs）

ログは、VictoriaLogs などの保存先に 2 つの方法のどちらかで送れます。**同時に使うのは 1 つだけ**（`SIMKIVO_LOG_SHIP`）なので、各記録は保存先に 1 回だけ入ります。どちらの方法でも同じ記録を同じ項目・同じストリームで入れ、`simkivo-api logs backfill` が保存先にない分を補うので、切り替えても履歴は 1 つのログのままです。

| `SIMKIVO_LOG_SHIP` | 送る役 | 取りこぼし |
|---|---|---|
| `none`（既定） | なし：ファイルだけ | – |
| `vector`（推奨） | [Vector](https://vector.dev) が `var/log/` のファイルを読む | なし。Vector はどこまで送ったかを覚え、ディスクにも溜めるので、保存先や回線が止まっても遅れるだけ |
| `syslog` | API が RFC 5424 のメッセージを `SIMKIVO_LOG_SYSLOG`（たとえば VictoriaLogs に送る rsyslog）に送る | 受け側に届かない間は捨てる（ファイルには残り、`logs backfill` で後から送れる） |

**記録の識別**：すべての記録に `log_id`（一意で、時刻順に並ぶ）、`app`（`SIMKIVO_LOG_APP`、`simkivo`）、`host`（`SIMKIVO_LOG_HOSTNAME`、ホスト名）、`kind` が入ります。VictoriaLogs では、どの経路で来ても、本文は `msg`、時刻は `ts`、ストリームは `app,host,kind` です。

**送っている間の手元のファイル**：履歴は保存先が持つので、ファイルは種類ごとの既定の代わりに `SIMKIVO_LOG_LOCAL_DAYS` 日（7）だけ残します。障害の後に補うには十分な長さです。監査ログは、これとは関係なく DB に `SIMKIVO_AUDIT_RETENTION_DAYS` 日残ります。

| 設定 | 既定 | 意味 |
|---|---|---|
| `SIMKIVO_LOG_SHIP` | `none` | `none`、`vector`、`syslog` |
| `SIMKIVO_LOG_SHIP_KINDS` | `api,llm,cloud,audit` | syslog と backfill で送る種類（Vector の設定も同じファイルを並べる）。すべての要求も送るなら `access` を足す |
| `SIMKIVO_LOG_LOCAL_DAYS` | 送っている間は `7` | ファイルを残す日数 |
| `SIMKIVO_LOG_SYSLOG` | – | `syslog` のときだけ：`tcp://host:port`（推奨）か `udp://host:port` |
| `SIMKIVO_LOG_SYSLOG_FACILITY` | `local0` | `syslog` のときだけ：`local0`〜`local7`、`user`、`daemon`、`auth`、`authpriv`、`syslog`、`kern` |
| `SIMKIVO_LOG_APP`、`SIMKIVO_LOG_HOSTNAME` | `simkivo`、ホスト名 | 各記録の `app` と `host`（syslog のメッセージの APP-NAME と HOSTNAME にも使う） |

### Vector

[`infra/logging/vector/vector.yaml`](../infra/logging/vector/vector.yaml) が `api`、`llm`、`cloud`、`audit` の `.jsonl`（とローテーションしたファイル）を読み、記録を書かれたまま VictoriaLogs の `/insert/jsonline` に送ります。読んだ位置は、VictoriaLogs が受け取ってから保存します。`EDIT` の 3 行（Vector のデータディレクトリ、Simkivo の `var/log`、VictoriaLogs のアドレス）を書き換えてください。Vector は設定ファイルの中の環境変数を既定では展開しません。初めて起動したときはファイルの末尾から読むので、それより前の記録は `logs backfill` で送ります。Vector 0.63.0 で確認しました。macOS では `brew install vector` で入れ、`var/log/` を読める launchd のサービスとして動かします。

### syslog（rsyslog）

API は 1 件を 1 つの RFC 5424 のメッセージとして送ります。重大度はレベルから、時刻は UTC でミリ秒まで、MSGID は種類、本文は記録の JSON です。TCP では octet counting（RFC 6587）で区切ります（rsyslog の `imtcp` は既定で読める）。UDP では 65000 バイトを超えるメッセージは捨てます。送信は別のスレッドで行い、API を遅くしません。障害の後には捨てた件数を記録し（`event: syslog.dropped`）、受け側が閉じた接続には次の送信の前に気づきます。`simkivo-api doctor` で受け側が接続を受け付けるかを確認できます。平文の TCP は LAN の中で使う前提です。TLS が必要なら、同じホストの rsyslog に送り、そこから転送してください。

rsyslog 側の設定は [`infra/logging/rsyslog/simkivo.conf`](../infra/logging/rsyslog/simkivo.conf) です。APP-NAME が `simkivo` のメッセージを解析し（`mmjsonparse`）、まとめて VictoriaLogs に送ります（`omhttp`）。VictoriaLogs が止まっている間は、メモリに 10 万件まで溜めます。`imtcp`、`omhttp`、`mmjsonparse` が必要です（Alpine では `rsyslog-http`、`rsyslog-mmjsonparse`）。rsyslog 8.2410 で確認しました。`server` と `serverport` を自分の VictoriaLogs に合わせてください。

### 切り替えと backfill

1. 古い方法を止め（Vector を止める、または `SIMKIVO_LOG_SHIP` を新しい値にする）、新しい方法を始め、API を再起動します（`scripts/services.sh restart`）。
2. 保存先にない分を送ります。

```sh
uv run simkivo-api logs backfill --to http://<victorialogs>:9428 [--since 2026-12-01] [--dry-run]
```

送る種類の、今のファイルとローテーションしたファイルを読み、その時間の範囲で VictoriaLogs が持っている `log_id` を問い合わせ、それ以外だけを送ります。syslog の受け側が止まっていた間に捨てた記録、何も送っていなかった間の記録、送り始めたときの履歴がこれで入ります。何度実行しても、2 回目以降は何も送りません。0.4.2 より前に書かれた行には、行から決まる `log_id`（毎回同じ）、このホスト、ファイルの種類を付け、0.4.1 の監査の行は入れ子を最上位に直すので、ほかの記録と同じ形になります。

### 検索（LogsQL）

```
kind:audit outcome:denied                    # 拒否された操作と失敗したログイン
event:run.cancel actor:alice
request_id:05efccba11764871                  # 1 つの要求に関わるすべて
kind:llm | stats by (model) sum(cost_usd)    # モデルごとの LLM の費用
app:=simkivo | stats count() as n, count_uniq(log_id) as ids   # n = ids なら各記録は 1 回だけ
```

### 1 台で試す

[`infra/logging/compose.yaml`](../infra/logging/compose.yaml) で、VictoriaLogs v1.55.0、rsyslog（ホストの 5514 番）、`--profile vector` を付ければ `SIMKIVO_LOG_DIR` を読む Vector を起動できます。

```sh
SIMKIVO_LOG_DIR=$PWD/var/log docker compose -f infra/logging/compose.yaml --profile vector up -d --build
# local.env：SIMKIVO_LOG_SHIP=vector（または SIMKIVO_LOG_SHIP=syslog と SIMKIVO_LOG_SYSLOG=tcp://127.0.0.1:5514）
scripts/services.sh restart
uv run simkivo-api logs backfill --to http://127.0.0.1:9428
# http://127.0.0.1:9428/select/vmui/ で kind:audit を検索
```

この構成で、両方の方法、それぞれの向きの切り替えと backfill、rsyslog と VictoriaLogs の停止、0.4.1 のログの行を確かめました。どの記録も VictoriaLogs にちょうど 1 回入り、経路によらず同じ項目でした。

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

## 以前の計算の KPI

```sh
uv run simkivo-api kpis backfill [--product crashbox] [--dry-run]
```

新しい版で増えた KPI を、それを持たない完了済みの計算に、`var/runs/` の結果から読み取って加えます。保存済みの値は変えません。今の版で計算すると値が変わる計算は、一覧に出します。置き換えるのは、クラッシュボックスの計算を比較に使えるかの判定（`crush_complete`、`history_complete`）だけです。加えた内容は計算に記録します（`_backfill`：時刻、版、キー）。ファイルがない、または短すぎて判定できない計算は、別に数えます。migration 0026 は、保存済みの最終速度から判定を決めます。速度がちょうど 0 と保存された計算は、このコマンドが時刻歴を読むまで比較に使いません。0026 への更新の後に実行してください。先に DB をバックアップしてください。結果が残っていない計算はそのままです。

## doctor

```sh
uv run simkivo-api doctor [--json] [--no-clusters] [--solvers solvers/]
```

インストールを確認し、OK / WARN / FAIL と直し方を表示します。Python、データディレクトリ、`secret.key` と `local.env` の権限、DB とマイグレーション、空き容量、ログディレクトリ、最新のバックアップの新しさ、ダッシュボードの証明書の期限、LLM のモードとキーの有無（値は出さない）、Ollama の応答、シングルサインオン、クラスタごとの SSH と、配ったソルバーのラッパーがリポジトリのものと同じか（0.4.1 から `simkivo deploy-solvers` と **Deploy solvers** が指紋を書く）を調べます。FAIL があれば終了コード 1 で終わります。サーバーと同じように `local.env` を読み込んだ状態で、リポジトリのルートで実行してください。
