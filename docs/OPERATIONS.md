# Operations: logs, syslog forwarding, audit trail, health, backups, doctor

[日本語](OPERATIONS.ja.md)

## Logs

The API writes JSON Lines (one JSON object per line) to `var/log/` (`SIMKIVO_LOG_DIR`), one file per kind, rotated at midnight UTC. Files and directory are owner-only.

| File | Contents | Kept (days) |
|---|---|---|
| `api.jsonl` | The application: warnings, errors with stack traces, start and stop | 14 |
| `access.jsonl` | HTTP requests: method, path, route, status, duration, user, channel. Successful GETs the dashboard repeats (lists, live state) are DEBUG and left out at the default level | 7 |
| `llm.jsonl` | Each LLM call: user, chat, provider, model, tokens, cost, latency, tools called | 30 |
| `cloud.jsonl` | Cloud operations (create, start, stop, delete, deploy): each step, outcome, duration | 90 |
| `audit.jsonl` | The audit trail (also in the database, below) | `SIMKIVO_AUDIT_RETENTION_DAYS` (365) |

Every line has `ts` (UTC, milliseconds), `level`, `logger`, `event` (a fixed name such as `http.request`, `llm.call`, `cloud.step`, `run.cancel`) and `msg`, then the request context `request_id`, `actor`, `via` (`web`, `token`, `mcp`, `chat`, `cli`), `client`, then the event's own fields. Exceptions add `error.type`, `error.message` and `error.stack`.

```json
{"ts": "2026-12-08T01:19:22.695Z", "level": "INFO", "logger": "simkivo.access", "event": "http.request",
 "msg": "POST /api/mcp 200 3 ms", "request_id": "05efccba11764871", "actor": "alice", "via": "mcp",
 "client": "192.0.2.10", "method": "POST", "path": "/api/mcp", "route": "/api/mcp", "status": 200, "duration_ms": 3}
```

- **Request ids.** Each request gets an id (or keeps the caller's `X-Request-ID`), returned in the `X-Request-ID` response header and written to every line about that request: quote it when reporting a problem.
- **Secrets are masked** in every line: fields named like a password, token, secret, cookie, key or authorization, and values that look like bearer tokens, Simkivo tokens (`skv_...`), API keys or JWTs.
- **Conversations stay out of the logs.** `llm.jsonl` records counts, not text. `SIMKIVO_LOG_LLM_CONTENT=1` adds the last user message and the answer (first 4000 characters each); keep it off unless you are debugging.
- The console (`var/api.log` when started by `scripts/services.sh`) gets warnings and errors only, in text form, so that start-up failures show there.

| Setting | Default | Meaning |
|---|---|---|
| `SIMKIVO_LOG_LEVEL` | `INFO` | Level of the log files (`DEBUG` adds the repeated GETs) |
| `SIMKIVO_LOG_DIR` | `$SIMKIVO_DATA/log` | Where the files go |
| `SIMKIVO_LOG_FILES` | `1` | `0`: no files, everything to the console |
| `SIMKIVO_LOG_FORMAT` | `text` | Console format: `text` or `json` (for a log collector reading standard output) |
| `SIMKIVO_LOG_CONSOLE_LEVEL` | `WARNING` (`SIMKIVO_LOG_LEVEL` without files) | Console level |
| `SIMKIVO_LOG_LLM_CONTENT` | `0` | Log prompts and answers |

To read them: `jq` works line by line, e.g. `jq 'select(.status >= 500)' var/log/access.jsonl` or `grep <request id> var/log/*.jsonl`.

## Forwarding to syslog (rsyslog, VictoriaLogs)

The API can also send its logs to a syslog server, for example an rsyslog that stores them in VictoriaLogs. The files in `var/log/` are written as before.

| Setting | Default | Meaning |
|---|---|---|
| `SIMKIVO_LOG_SYSLOG` | – (off) | `tcp://host:port` (recommended) or `udp://host:port` |
| `SIMKIVO_LOG_SYSLOG_KINDS` | `api,llm,cloud,audit` | Which logs to send; add `access` for every request |
| `SIMKIVO_LOG_SYSLOG_FACILITY` | `local0` | `local0` ... `local7`, `user`, `daemon`, `auth`, `authpriv`, `syslog`, `kern` |
| `SIMKIVO_LOG_SYSLOG_APPNAME` | `simkivo` | APP-NAME of the messages |
| `SIMKIVO_LOG_SYSLOG_HOSTNAME` | the host's name | HOSTNAME of the messages |

Each record is one RFC 5424 message: severity from the level, timestamp in UTC with milliseconds, MSGID = the kind (`api`, `llm`, `cloud`, `audit`, `access`), and as the message the same masked JSON object as in the files. Over TCP, messages are framed with octet counting (RFC 6587), which rsyslog's `imtcp` reads by default. UDP messages above 65000 bytes are dropped.

Sending never slows the API down: records are queued and sent by a background thread. While the receiver is unreachable they are dropped (the files keep them) and, once it is back, the number dropped is logged (`event: syslog.dropped`). A receiver that closed the connection is noticed before the next send, so a restart of rsyslog loses nothing that is counted as sent. `simkivo-api doctor` checks that a TCP receiver accepts connections. Plain TCP is meant for the LAN; for TLS, send to a local rsyslog and let it forward with TLS.

**rsyslog → VictoriaLogs.** [`infra/logging/rsyslog/simkivo.conf`](../infra/logging/rsyslog/simkivo.conf) is the rsyslog side: it takes the messages with APP-NAME `simkivo`, parses the JSON (`mmjsonparse`), adds `host`, `kind` and `app`, and posts batches of JSON lines to VictoriaLogs (`omhttp` to `/insert/jsonline`, with `msg` as the message, `ts` as the time and `app,host,kind` as the stream). Every field is then searchable, for example in LogsQL:

```
kind:audit outcome:denied                    # refused actions and failed sign-ins
event:run.cancel actor:alice
request_id:05efccba11764871                  # everything about one request
kind:llm | stats by (model) sum(cost_usd)    # LLM cost per model
```

rsyslog keeps up to 100000 records in memory while VictoriaLogs is down and sends them when it is back. It needs the `omhttp` and `mmjsonparse` modules (Alpine: `rsyslog-http`, `rsyslog-mmjsonparse`; tested with rsyslog 8.2410 and VictoriaLogs v1.55.0). Set `server` and `serverport` to your VictoriaLogs.

To try it on one machine, [`infra/logging/compose.yaml`](../infra/logging/compose.yaml) starts both:

```sh
docker compose -f infra/logging/compose.yaml up -d --build
# local.env: SIMKIVO_LOG_SYSLOG=tcp://127.0.0.1:5514
scripts/services.sh restart
# http://127.0.0.1:9428/select/vmui/ : query kind:audit
```

## Audit trail

Who did what, when, through which channel and how it ended. Administrators see it on the **Audit** page (filter by user, action, outcome and dates; download CSV) or at `GET /api/admin/audit?actor=&action=&outcome=&since=&until=&limit=&format=csv`.

Recorded:

- every change made through the API: runs (create, cancel, retry, delete), studies (create, change, share, delete), trials, chats (create, share, delete, approve or reject a card), clusters, cloud servers and clusters, browser terminals, roles, API tokens; with the HTTP status, so refused attempts are there too (`denied`)
- sign-ins, successful and failed (with the user name tried), password or single sign-on
- actions the chat assistant ran after an approval (`chat.tool.<tool>`, `via: chat`, or `mcp` for an MCP client's request), with their arguments and the ids they created
- MCP tool calls (`mcp.tool`)
- CLI commands that change users and tokens, and backups (`via: cli`)

Reads are not recorded. Records older than `SIMKIVO_AUDIT_RETENTION_DAYS` (365) are removed at start and once a day; `audit.jsonl` keeps the same number of days.

## Health

| Endpoint | Sign-in | Answers |
|---|---|---|
| `GET /api/healthz` | no | `{"ok": true, "version": ...}` while the process runs |
| `GET /api/readyz` | no (details when signed in) | `ready`, `degraded` or `not_ready` (503). Only the database and the free space of the data directory make it not ready; clusters (SSH, solver wrappers) and LLM providers only degrade it. Cloud clusters that are stopped are not woken up. Cached 30 s |

`scripts/services.sh status` shows the API's readiness.

## Backups

```sh
uv run simkivo-api backup [--dir DIR] [--keep N]
```

copies the database with SQLite's online backup (safe while the server runs) to `var/backup/simkivo-YYYYmmdd-HHMMSS.db` (owner-only) and keeps the newest `N`. The API also takes one every `SIMKIVO_BACKUP_INTERVAL_HOURS` (24; `0` turns it off) and keeps `SIMKIVO_BACKUP_KEEP` (14). `SIMKIVO_BACKUP_DIR` puts them elsewhere: another disk is better.

Not included: `var/secret.key` (without it every user signs in again; tokens keep working), `var/runs/` (results), `var/cloud/` (cloud servers' keys), `var/tls/`. Back those up separately.

To restore: stop the API (`scripts/services.sh stop`), copy a backup over `var/simkivo.db`, start it again. A backup from an older version is upgraded when the API starts.

## Doctor

```sh
uv run simkivo-api doctor [--json] [--no-clusters] [--solvers solvers/]
```

checks the installation and prints OK / WARN / FAIL with what to do: Python, the data directory, the permissions of `secret.key` and `local.env`, the database and its migrations, free space, the log directory, how recent the newest backup is, the dashboard certificate's expiry, the LLM mode and whether its keys are set (never their values), whether Ollama answers, single sign-on, and per cluster: SSH, and whether the solver wrappers deployed there match the repository's (`simkivo deploy-solvers` or **Deploy solvers** writes their fingerprint since 0.4.1). Exits with 1 when something fails. Run it from the repository root, with `local.env` loaded as for the server.
