# Operations: logs, shipping to a log store, audit trail, health, backups, doctor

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

While the logs are shipped to a log store (below), every file is kept `SIMKIVO_LOG_LOCAL_DAYS` (7) days.

Every line has `ts` (UTC, milliseconds), `log_id`, `app`, `host`, `kind`, `level`, `logger`, `event` (a fixed name such as `http.request`, `llm.call`, `cloud.step`, `run.cancel`) and `msg`, then the request context `request_id`, `actor`, `via` (`web`, `token`, `mcp`, `chat`, `cli`), `client`, then the event's own fields. Exceptions add `error.type`, `error.message` and `error.stack`.

```json
{"ts": "2026-12-08T01:19:22.695Z", "log_id": "19afc1d2a37-5f0c2e81b4a9", "app": "simkivo", "host": "simkivo-server",
 "kind": "access", "level": "INFO", "logger": "simkivo.access", "event": "http.request",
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

## Shipping to a log store (Vector or syslog → VictoriaLogs)

The logs can be shipped to a log store such as VictoriaLogs in one of two ways, **one at a time** (`SIMKIVO_LOG_SHIP`), so that every record lands there once. Both put the same records with the same fields in the same streams, and `simkivo-api logs backfill` fills in what the store lacks, so after switching, the whole history is still one log.

| `SIMKIVO_LOG_SHIP` | Who sends | Losses |
|---|---|---|
| `none` (default) | nobody: files only | – |
| `vector` (recommended) | [Vector](https://vector.dev) reads the files in `var/log/` | none: Vector remembers how far it got and keeps a disk buffer; a store or network outage only delays |
| `syslog` | the API sends RFC 5424 messages to `SIMKIVO_LOG_SYSLOG`, e.g. an rsyslog that posts to VictoriaLogs | while the receiver is unreachable records are dropped (the files keep them; `logs backfill` sends them later) |

**Record identity.** Every record carries `log_id` (unique, ordered by time), `app` (`SIMKIVO_LOG_APP`, `simkivo`), `host` (`SIMKIVO_LOG_HOSTNAME`, the host's name) and `kind`. In VictoriaLogs, `msg` is the message, `ts` the time and `app,host,kind` the stream, whichever way a record came.

**Local files while shipping.** The store keeps the history, so the files are kept `SIMKIVO_LOG_LOCAL_DAYS` days (7) instead of each kind's default; long enough to backfill after an outage. The audit trail stays in the database for `SIMKIVO_AUDIT_RETENTION_DAYS` regardless.

| Setting | Default | Meaning |
|---|---|---|
| `SIMKIVO_LOG_SHIP` | `none` | `none`, `vector` or `syslog` |
| `SIMKIVO_LOG_SHIP_KINDS` | `api,llm,cloud,audit` | Kinds shipped by syslog and backfill (the Vector config lists the same files); add `access` for every request |
| `SIMKIVO_LOG_LOCAL_DAYS` | `7` while shipping | Days the files are kept |
| `SIMKIVO_LOG_SYSLOG` | – | `syslog` only: `tcp://host:port` (recommended) or `udp://host:port` |
| `SIMKIVO_LOG_SYSLOG_FACILITY` | `local0` | `syslog` only: `local0` ... `local7`, `user`, `daemon`, `auth`, `authpriv`, `syslog`, `kern` |
| `SIMKIVO_LOG_APP`, `SIMKIVO_LOG_HOSTNAME` | `simkivo`, the host's name | `app` and `host` of every record (also APP-NAME and HOSTNAME of syslog messages) |

### Vector

[`infra/logging/vector/vector.yaml`](../infra/logging/vector/vector.yaml) reads `api`, `llm`, `cloud` and `audit` `.jsonl` (and their rotated files), sends each record as written to VictoriaLogs `/insert/jsonline`, and saves its position only after VictoriaLogs accepted the records. Edit the three lines marked `EDIT` (its data directory, Simkivo's `var/log`, the VictoriaLogs address); Vector does not expand environment variables in its configuration. On its very first start it reads from the end of the files: send older records with `logs backfill`. Tested with Vector 0.63.0. On macOS: `brew install vector`, run it as a launchd service with read access to `var/log/`.

### syslog (rsyslog)

The API sends each record as one RFC 5424 message: severity from the level, time in UTC with milliseconds, MSGID = the kind, message = the record's JSON. Over TCP messages are framed with octet counting (RFC 6587), which rsyslog's `imtcp` reads by default; UDP messages above 65000 bytes are dropped. Sending happens in a background thread and never slows the API; after an outage the number of records dropped is logged (`event: syslog.dropped`), and a receiver that closed the connection is noticed before the next send. `simkivo-api doctor` checks that the receiver accepts connections. Plain TCP is meant for the LAN; for TLS, send to a local rsyslog and let it forward.

[`infra/logging/rsyslog/simkivo.conf`](../infra/logging/rsyslog/simkivo.conf) is the rsyslog side: messages with APP-NAME `simkivo` are parsed (`mmjsonparse`) and posted in batches to VictoriaLogs (`omhttp`); up to 100000 records wait in memory while VictoriaLogs is down. It needs `imtcp`, `omhttp` and `mmjsonparse` (Alpine: `rsyslog-http`, `rsyslog-mmjsonparse`); tested with rsyslog 8.2410. Set `server` and `serverport` to your VictoriaLogs.

### Switching and backfill

1. Stop the old way (stop Vector, or set the new `SIMKIVO_LOG_SHIP`), start the new one, restart the API (`scripts/services.sh restart`).
2. Send what the store lacks:

```sh
uv run simkivo-api logs backfill --to http://<victorialogs>:9428 [--since 2026-12-01] [--dry-run]
```

It reads the current and rotated files of the shipped kinds, asks VictoriaLogs which `log_id`s it holds for their time range, and sends only the others: records dropped while a syslog receiver was down, those written while nothing shipped, and the history when shipping starts. Running it again sends nothing. Lines written before 0.4.2 get a `log_id` derived from the line (the same on every run), this host and the kind of their file, and 0.4.1 audit lines are flattened, so they look like the others.

### Querying (LogsQL)

```
kind:audit outcome:denied                    # refused actions and failed sign-ins
event:run.cancel actor:alice
request_id:05efccba11764871                  # everything about one request
kind:llm | stats by (model) sum(cost_usd)    # LLM cost per model
app:=simkivo | stats count() as n, count_uniq(log_id) as ids   # n = ids: each record once
```

### Trying it on one machine

[`infra/logging/compose.yaml`](../infra/logging/compose.yaml) starts VictoriaLogs v1.55.0, rsyslog (host port 5514) and, with `--profile vector`, Vector reading `SIMKIVO_LOG_DIR`:

```sh
SIMKIVO_LOG_DIR=$PWD/var/log docker compose -f infra/logging/compose.yaml --profile vector up -d --build
# local.env: SIMKIVO_LOG_SHIP=vector   (or SIMKIVO_LOG_SHIP=syslog, SIMKIVO_LOG_SYSLOG=tcp://127.0.0.1:5514)
scripts/services.sh restart
uv run simkivo-api logs backfill --to http://127.0.0.1:9428
# http://127.0.0.1:9428/select/vmui/ : query kind:audit
```

This setup was used to test both ways, a switch in each direction with a backfill, rsyslog and VictoriaLogs outages, and 0.4.1 log lines: every record ended up in VictoriaLogs exactly once, with the same fields whichever way it came.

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

## KPIs of earlier runs

```sh
uv run simkivo-api kpis backfill [--product crashbox] [--dry-run]
```

adds KPIs that a newer version introduced to completed runs that lack them, read from the results in `var/runs/`. A stored value is not changed; where the current version would compute another one, the run is listed. Only the verdict whether a crash box run can be compared (`crush_complete`, `history_complete`) is replaced. What was added is noted in the run (`_backfill`: time, version, keys). Runs whose files are missing or too short to judge are counted separately. The upgrade to migration 0026 takes the verdict from the stored final speed; crash box runs with a stored speed of exactly 0 are not compared until this command has read their time history, so run it after that upgrade. Back up the database first. Runs without stored results stay as they are.

## Doctor

```sh
uv run simkivo-api doctor [--json] [--no-clusters] [--solvers solvers/]
```

checks the installation and prints OK / WARN / FAIL with what to do: Python, the data directory, the permissions of `secret.key` and `local.env`, the database and its migrations, free space, the log directory, how recent the newest backup is, the dashboard certificate's expiry, the LLM mode and whether its keys are set (never their values), whether Ollama answers, single sign-on, and per cluster: SSH, and whether the solver wrappers deployed there match the repository's (`simkivo deploy-solvers` or **Deploy solvers** writes their fingerprint since 0.4.1). Exits with 1 when something fails. Run it from the repository root, with `local.env` loaded as for the server.
