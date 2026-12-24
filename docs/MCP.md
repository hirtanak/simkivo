# API tokens and the MCP server

[日本語](MCP.ja.md)

Simkivo 0.4.1 lets scripts and AI assistants outside the dashboard use it:

- **API tokens** authenticate scripts, CI jobs and MCP clients against the REST API.
- **The MCP server** (Model Context Protocol) at `/api/mcp` gives AI assistants such as Claude Code, Claude Desktop or any other MCP client the same tools as the dashboard's chat assistant: read runs and studies, check designs, and propose runs.

**Nothing that starts or stops cluster work runs from outside.** A request to submit, restart or cancel runs becomes an approval card in the dashboard, and runs only when you approve it there.

## API tokens

Create a token on the dashboard's **API tokens** page (link in the top bar), or with the CLI on the server:

```sh
uv run simkivo-api token create alice --name ci --scopes read --days 30
uv run simkivo-api token list [alice]
uv run simkivo-api token revoke <id>
```

The token (`skv_<id>_<secret>`) is shown once. Only a hash of it is stored. Send it as a header:

```sh
curl --cacert var/tls/ca.crt -H "Authorization: Bearer $SIMKIVO_TOKEN" https://<server>:8443/api/runs
```

| Scope | Allows |
|---|---|
| `read` | GET requests; MCP read tools and resources |
| `write` | also other requests (no CSRF header needed); from MCP, proposing runs for approval and creating empty studies |
| `admin` | administrator endpoints (`/api/admin/...`). Only administrators can create it, and it stops working if the user stops being one |

- A token acts as its user: it sees and changes what that user may, and never more.
- Tokens expire after 90 days by default (at most `SIMKIVO_TOKEN_MAX_DAYS`, 365). Each one is limited to `SIMKIVO_TOKEN_RATE` requests per minute (120).
- A token cannot create tokens, approve or reject approval cards, open a browser terminal or sign in.
- Revoking a token takes effect at once. Administrators see and revoke everyone's tokens (`/api/admin/tokens`).
- Every change made with a token is in the audit trail with `via: token` (or `mcp`).

The REST API is described at `https://<server>:8443/api/docs` (Swagger UI, for signed-in users; **Authorize** takes a token) and `/api/openapi.json`. `SIMKIVO_API_DOCS=0` turns both off.

## The MCP server

- Endpoint: `https://<server>:8443/api/mcp` (Streamable HTTP, stateless: one JSON-RPC message or batch per POST, a JSON answer; GET answers 405).
- Protocol versions: 2025-11-25, 2025-06-18 and 2025-03-26.
- Authentication: an API token (`Authorization: Bearer ...`). Requests from a browser page of another origin are refused.
- Reach: like a browser, the client's machine must be in `SIMKIVO_ALLOW` and trust the dashboard's CA (`var/tls/ca.crt`).

### Connect a client

**Claude Code** (HTTP):

```sh
export NODE_EXTRA_CA_CERTS=/path/to/ca.crt   # the dashboard's CA (var/tls/ca.crt on the server)
claude mcp add --transport http simkivo https://<server>:8443/api/mcp \
  --header "Authorization: Bearer skv_..."
```

**Clients that only start local (stdio) servers**: `simkivo-mcp` relays standard input and output to the server. It uses only the Python standard library: install Simkivo, or copy `services/api/src/simkivo_api/mcp_stdio.py` and run it with `python3`.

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

`--insecure` skips certificate checks (test setups only).

### Tools

| Tool | Scope | What it does |
|---|---|---|
| `list_studies`, `get_study`, `list_runs`, `get_run`, `compare_runs`, `rank_runs`, `get_product`, `check_design` | read | As in the chat assistant |
| `wait_for_runs` | read | Waits for runs to finish, at most 120 s per call (call it again) |
| `screen_surrogate`, `predict_designs`, `predict_field`, `get_surrogate` | read | Predictions of a study's surrogates (KPIs of many designs; a design's surface pressure summarised as drag per surface group) and a surrogate's state |
| `list_run_files` | read | Result files of a run brought back from the cluster (logs, histories, pictures) |
| `read_run_file` | read | Last lines, lines matching a regular expression, or a range of a text result file |
| `view_run_image` | read | A PNG/JPEG result file, returned as an MCP image |
| `create_study` | write | Creates an empty study (no cluster time) |
| `set_study_constraints` | write | Replaces a study's limits on result KPIs, e.g. stress ≤ 200 MPa (no cluster time) |
| `train_surrogate` | write | Fits a surrogate of a study's KPIs or surface field (no cluster time; a neural one on the GPU host if configured) |
| `submit_run`, `submit_study`, `create_trial`, `restart_run`, `cancel_run` | write | **Proposes** the action: returns `status: pending_approval`, an `approval_id`, the link to approve it and the same preview the dashboard shows |
| `get_approval` | write | State of a proposal: `pending_approval`, `approved` (with the result: run ids...), `rejected` (with your reason), `failed` or `not_found` |

Resources: `simkivo://studies`, `simkivo://runs`, `simkivo://study/{id}`, `simkivo://run/{id}`, `simkivo://run/{id}/log`, `simkivo://run/{id}/series`. Prompts: `design_study` (product, goal, cluster) and `compare_report` (study_id or run_ids).

### Approving a client's request

Each token has its own chat in the dashboard, **MCP: \<token name\>**. A proposal appears there as an approval card (the chat list marks it with ●). **Approve** runs it and stores the result for the client to read with `get_approval`; **Reject** asks for an optional reason, which the client gets back. One proposal per token waits at a time; the client is told to wait until you decide. These chats take no messages, and deleting one does not affect its token.

## What is logged

Every MCP tool call is in the audit trail (`mcp.tool`, with its arguments), and so is the action that runs after your approval (`chat.tool.submit_run` and so on, `via: mcp`). The access log has each request with the token's user. Token values are never logged.
