"""MCP server (Model Context Protocol) at /api/mcp: external AI clients use Simkivo's tools.

Streamable HTTP, stateless: each POST carries one JSON-RPC message (or a batch) and gets a JSON
answer; GET is 405 (no server-initiated stream). Clients authenticate with an API token
(`Authorization: Bearer skv_...`); requests with an Origin header from another host are refused
(DNS rebinding).

Tools are the chat assistant's, with the same permissions (own runs, studies shared with the
user). Read tools need the token scope `read`. Actions that start or stop cluster work never run
from here: they become an approval card in the user's chat "MCP: <token name>", and run only when
the user approves it in the dashboard; the client follows the request with get_approval.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from .chat import IMAGES_KEY, WAIT_LIMIT_S, Toolbox
from .runner import _public

log = logging.getLogger(__name__)

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
MCP_WAIT_LIMIT_S = min(120, WAIT_LIMIT_S)
READ_TOOLS = ("get_product", "list_runs", "get_run", "compare_runs", "check_design", "rank_runs",
              "list_studies", "get_study", "wait_for_runs", "screen_surrogate", "predict_designs",
              "predict_field", "get_surrogate", "list_run_files", "read_run_file", "view_run_image",
              "cluster_status")
WRITE_TOOLS = ("create_study", "set_study_constraints", "train_surrogate")  # no cluster time: run at once with the write scope
APPROVAL_NOTE = (" From MCP this does not run: it puts an approval card to the user in the Simkivo "
                 "dashboard and returns an approval_id; follow it with get_approval.")

INSTRUCTIONS = """Simkivo runs CAE simulations (CAD -> mesh -> solver on HPC clusters) and keeps
runs, design studies and their KPIs. Read with list_studies / get_study / list_runs / get_run /
rank_runs / compare_runs; check parameters with check_design (free) before proposing runs.
submit_run, submit_study, create_trial, restart_run and cancel_run do NOT run directly: each puts
one approval card to the user in the dashboard (one at a time per token). Tell the user what you
proposed and where to approve it, then call get_approval until it is approved or rejected, and
wait_for_runs for the KPIs. Never invent run ids or KPIs."""

try:
    SERVER_VERSION = version("simkivo-api")
except PackageNotFoundError:  # pragma: no cover - running from a source tree without install
    SERVER_VERSION = "0"


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def _has(scopes: set[str], need: str) -> bool:
    """admin includes write, write includes read."""
    order = {"read": 0, "write": 1, "admin": 2}
    return any(order.get(s, -1) >= order[need] for s in scopes)


def _public_base(request: Request) -> str:
    if url := os.environ.get("SIMKIVO_PUBLIC_URL"):
        return url.rstrip("/")
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost"
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{proto}://{host}"


def _text(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


class McpSession:
    """One request's view: the token's user and scopes, the app's services."""

    def __init__(self, request: Request) -> None:
        self.request = request
        state = request.app.state
        self.chats, self.studies, self.runner, self.audit = (state.chats, state.studies,
                                                             state.runner, state.audit)
        self.user: str = request.state.user
        tok = request.state.token
        self.token_id, self.token_name, self.scopes = tok.token_id, tok.name, tok.scopes
        self.client_name = ""

    def toolbox(self) -> Toolbox:
        return self.chats.toolbox_for(self.user)

    # -- tools ------------------------------------------------------------------------------

    def tool_defs(self) -> list[dict]:
        tb = self.toolbox()
        out = []
        for name, t in tb.tools.items():
            if name in READ_TOOLS:
                need, ro = "read", True
            elif name in WRITE_TOOLS or t.needs_approval:
                need, ro = "write", False
            else:
                continue  # e.g. tools a bench adds to its own chats
            if not _has(self.scopes, need):
                continue
            schema = t.spec.parameters
            desc = t.spec.description
            if name == "wait_for_runs":
                schema = json.loads(json.dumps(schema))
                schema["properties"]["timeout_s"]["maximum"] = MCP_WAIT_LIMIT_S
            if t.needs_approval:
                desc += APPROVAL_NOTE
            out.append({"name": name, "title": name.replace("_", " ").capitalize(),
                        "description": desc, "inputSchema": schema,
                        "annotations": {"readOnlyHint": ro, "destructiveHint": name == "cancel_run",
                                        "idempotentHint": ro, "openWorldHint": False}})
        if _has(self.scopes, "write"):
            out.append({"name": "get_approval", "title": "Get approval",
                        "description": "State of a request made with submit_run, submit_study, "
                                       "create_trial, restart_run or cancel_run: pending_approval, "
                                       "approved (with the result), rejected (with the user's reason), "
                                       "failed or not_found.",
                        "inputSchema": {"type": "object", "properties": {
                            "approval_id": {"type": "string"}}, "required": ["approval_id"],
                            "additionalProperties": False},
                        "annotations": {"readOnlyHint": True, "idempotentHint": True,
                                        "openWorldHint": False}})
        return out

    async def call_tool(self, name: str, args: dict) -> dict:
        allowed = {t["name"] for t in self.tool_defs()}
        if name not in allowed:
            known = name in self.toolbox().tools or name == "get_approval"
            raise RpcError(-32602, f"tool {name!r} " + ("needs a token with the write scope"
                                                        if known else "not found"))
        try:
            out = await self._call(name, args)
            is_error = isinstance(out, dict) and "error" in out and len(out) == 1
        except ValidationError as e:
            out, is_error = {"error": "invalid parameters: " + "; ".join(
                f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors(include_url=False))}, True
        except (ValueError, KeyError, PermissionError, TypeError) as e:
            out, is_error = {"error": str(e).strip("'\"")}, True
        status = out.get("status") if isinstance(out, dict) else None
        self.audit.record("mcp.tool", target_type="tool", target_id=name,
                          outcome="failed" if is_error else "ok", arguments=_clip(args),
                          **({"status": status} if status else {}),
                          **({"error": str(out.get("error"))[:500]} if is_error else {}))
        refs = out.pop(IMAGES_KEY, []) if isinstance(out, dict) else []
        pictures = [{"type": "image", "data": base64.b64encode(im.data).decode(), "mimeType": im.media_type}
                    for ref in refs if (im := self.chats._image(ref))]
        structured = out if isinstance(out, dict) else {"items": out}
        return {"content": [{"type": "text", "text": _text(out)}, *pictures], "structuredContent": structured,
                "isError": is_error}

    async def _call(self, name: str, args: dict) -> Any:
        if name == "get_approval":
            chat_id, _, call_id = str(args.get("approval_id", "")).partition(".")
            chat = self.chats.store.get(chat_id)
            if chat is not None and chat.owner_id != self.user:
                chat = None
            return {"approval_id": args.get("approval_id"), **self.chats.approval(chat, call_id)}
        tb = self.toolbox()
        tool = tb.tools[name]
        if tool.needs_approval:
            chat = self.chats.mcp_chat(self.user, self.token_id, self.token_name)
            res = self.chats.propose(chat, name, args, self.client_name)
            if "error" in res:
                return {"error": res["error"]}
            return {"status": "pending_approval", "approval_id": f"{chat.id}.{res['call_id']}",
                    "approve_url": f"{_public_base(self.request)}/chat?id={chat.id}",
                    "preview": res["preview"],
                    "next": "ask the user to approve it in the dashboard, then call get_approval"}
        from simkivo_llm import argument_errors

        if errs := argument_errors(tool.spec, args):
            return {"error": "invalid arguments: " + "; ".join(errs)}
        if name == "wait_for_runs":
            args = {**args, "timeout_s": min(int(args.get("timeout_s", 60)), MCP_WAIT_LIMIT_S)}
        return await tool.handler(**args)

    # -- resources --------------------------------------------------------------------------

    def resources(self) -> list[dict]:
        out = [{"uri": "simkivo://studies", "name": "studies", "title": "Design studies",
                "mimeType": "application/json"},
               {"uri": "simkivo://runs", "name": "runs", "title": "Recent runs",
                "mimeType": "application/json"}]
        for st in self.studies.list(self.user)[:50]:
            out.append({"uri": f"simkivo://study/{st.id}", "name": f"study-{st.id}",
                        "title": f"Study: {st.name}", "mimeType": "application/json"})
        return out

    @staticmethod
    def templates() -> list[dict]:
        return [
            {"uriTemplate": "simkivo://study/{study_id}", "name": "study", "title": "A design study",
             "mimeType": "application/json"},
            {"uriTemplate": "simkivo://run/{run_id}", "name": "run", "title": "A run",
             "mimeType": "application/json"},
            {"uriTemplate": "simkivo://run/{run_id}/log", "name": "run-log",
             "title": "The end of a run's job log", "mimeType": "text/plain"},
            {"uriTemplate": "simkivo://run/{run_id}/series", "name": "run-series",
             "title": "A run's time series (results)", "mimeType": "application/json"},
        ]

    async def read_resource(self, uri: str) -> dict:
        if not uri.startswith("simkivo://"):
            raise RpcError(-32602, f"unknown resource {uri!r}")
        parts = uri.removeprefix("simkivo://").strip("/").split("/")
        text, mime = None, "application/json"
        try:
            if parts == ["studies"]:
                text = _text(await self.toolbox().list_studies(include_archived=True))
            elif parts == ["runs"]:
                text = _text(await self.toolbox().list_runs(limit=50))
            elif len(parts) == 2 and parts[0] == "study":
                text = _text(await self.toolbox().get_study(parts[1]))
            elif len(parts) >= 2 and parts[0] == "run":
                run = self.studies.readable_run(self.user, parts[1])
                if len(parts) == 2:
                    text = _text(_public(run))
                elif parts[2] == "log":
                    text, mime = await self.runner.tail(run.id, 200), "text/plain"
                elif parts[2] == "series":
                    f = self.runner.run_dir(run.id) / "results" / "series.json"
                    if not f.exists():
                        raise RpcError(-32002, f"no series for run {run.id} (state {run.state})")
                    text = f.read_text()
        except (KeyError, ValueError) as e:
            raise RpcError(-32002, f"resource not found: {uri}", str(e)) from e
        if text is None:
            raise RpcError(-32002, f"resource not found: {uri}")
        return {"contents": [{"uri": uri, "mimeType": mime, "text": text}]}


# --- prompts -----------------------------------------------------------------------------

PROMPTS = [
    {"name": "design_study", "title": "Design study",
     "description": "Plan and run a parameter study for a product towards a goal.",
     "arguments": [{"name": "product", "description": "product name (get_product lists its "
                    "parameters)", "required": True},
                   {"name": "goal", "description": "what to improve, e.g. lower peak force at "
                    "the same mass", "required": True},
                   {"name": "cluster", "description": "cluster to run on", "required": False}]},
    {"name": "compare_report", "title": "Comparison report",
     "description": "Compare the designs of a study (or given runs) against the baseline and "
                    "write a short report.",
     "arguments": [{"name": "study_id", "required": False},
                   {"name": "run_ids", "description": "comma-separated", "required": False}]},
]


def prompt_messages(name: str, args: dict) -> dict:
    if name == "design_study":
        if not args.get("product") or not args.get("goal"):
            raise RpcError(-32602, "product and goal are required")
        cluster = f" on cluster {args['cluster']}" if args.get("cluster") else ""
        text = (f"Plan a design study for the Simkivo product {args['product']}{cluster}. Goal: "
                f"{args['goal']}.\n1. get_product, then list_studies for an existing study.\n"
                "2. create_study with objectives that match the goal (or reuse one).\n"
                "3. Propose a first trial with create_trial kind doe (8-12 designs over the "
                "parameters that matter), include_baseline true. It needs my approval in the "
                "dashboard: tell me what you proposed and the approval link.\n"
                "4. After approval, wait_for_runs, then rank_runs and summarise the best designs "
                "with numbers and units, and propose the next trial (refine or suggest).")
    elif name == "compare_report":
        if not args.get("study_id") and not args.get("run_ids"):
            raise RpcError(-32602, "give study_id or run_ids")
        what = (f"the study {args['study_id']}" if args.get("study_id")
                else f"the runs {args['run_ids']}")
        text = (f"Write a short engineering report on {what} in Simkivo: rank_runs (and "
                "compare_runs against the baseline), quote KPI values with units and the "
                "verdicts exactly as given, call changes below 0.5 % noise, and list the "
                "Pareto-optimal designs if there are two objectives. Give dashboard links.")
    else:
        raise RpcError(-32602, f"unknown prompt {name!r}")
    return {"description": next(p["description"] for p in PROMPTS if p["name"] == name),
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}


def _clip(args: dict, limit: int = 2000) -> dict:
    s = _text(args)
    return args if len(s) <= limit else {"_truncated": s[:limit]}


# --- dispatch ----------------------------------------------------------------------------

async def _dispatch(session: McpSession, msg: dict) -> dict | None:
    method, params = msg.get("method"), msg.get("params") or {}
    if not isinstance(params, dict):
        raise RpcError(-32602, "params must be an object")
    if method == "initialize":
        asked = params.get("protocolVersion")
        session.client_name = str((params.get("clientInfo") or {}).get("name", ""))[:60]
        return {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False},
                                 "resources": {"subscribe": False, "listChanged": False},
                                 "prompts": {"listChanged": False}},
                "serverInfo": {"name": "simkivo", "title": "Simkivo", "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": session.tool_defs()}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(args, dict):
            raise RpcError(-32602, "tools/call needs name and an arguments object")
        session.client_name = session.client_name or str(
            session.request.headers.get("user-agent", ""))[:60]
        return await session.call_tool(name, args)
    if method == "resources/list":
        return {"resources": session.resources()}
    if method == "resources/templates/list":
        return {"resourceTemplates": session.templates()}
    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str):
            raise RpcError(-32602, "resources/read needs uri")
        return await session.read_resource(uri)
    if method == "prompts/list":
        return {"prompts": PROMPTS}
    if method == "prompts/get":
        return prompt_messages(str(params.get("name")), params.get("arguments") or {})
    raise RpcError(-32601, f"method not found: {method}")


async def _one(session: McpSession, msg: Any) -> dict | None:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    if "method" not in msg:
        return None  # a response to us (we never ask): ignore
    is_request = "id" in msg
    try:
        result = await _dispatch(session, msg)
    except RpcError as e:
        if not is_request:
            return None
        err = {"code": e.code, "message": e.message, **({"data": e.data} if e.data else {})}
        return {"jsonrpc": "2.0", "id": msg["id"], "error": err}
    except Exception:
        log.exception("MCP %s failed", msg.get("method"))
        if not is_request:
            return None
        return {"jsonrpc": "2.0", "id": msg["id"],
                "error": {"code": -32603, "message": "internal error; see the API log"}}
    if not is_request:  # notification (notifications/initialized, cancelled, ...)
        return None
    return {"jsonrpc": "2.0", "id": msg["id"], "result": result}


def origin_ok(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True  # MCP clients are not browsers
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return origin.split("://", 1)[-1].rstrip("/") == host


async def handle(request: Request) -> Response:
    if not origin_ok(request):
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32600, "message": "origin not allowed"}}, 403)
    if getattr(request.state, "token", None) is None:
        return JSONResponse({"detail": "MCP needs an API token (Authorization: Bearer skv_...)"},
                            401, headers={"WWW-Authenticate": "Bearer"})
    try:
        body = json.loads(await request.body() or b"null")
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "parse error"}}, 400)
    session = McpSession(request)
    if isinstance(body, list):
        if not body:
            return JSONResponse({"jsonrpc": "2.0", "id": None,
                                 "error": {"code": -32600, "message": "empty batch"}}, 400)
        out = [r for m in body if (r := await _one(session, m)) is not None]
        return JSONResponse(out) if out else Response(status_code=202)
    out = await _one(session, body)
    return JSONResponse(out) if out is not None else Response(status_code=202)
