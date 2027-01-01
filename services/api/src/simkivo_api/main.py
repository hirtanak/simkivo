"""FastAPI app: runs, products, clusters, results, SSE events, chat, login.

    uv run simkivo-api                      # serve on http://127.0.0.1:8000
    uv run simkivo-api user add NAME        # create a login (prompts for the password)
    uv run simkivo-api token create NAME    # an API token for scripts and MCP clients
    uv run simkivo-api db current|upgrade|history   # schema migrations
    uv run simkivo-api backup | doctor      # database backup; check the installation

Bind to localhost only: browsers reach it through the dashboard's HTTPS server.
"""


import asyncio
import html
import json
import logging
import os
import shutil
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.openapi.utils import get_openapi
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, ValidationError
from simkivo_llm import allowed_kinds, current_mode, is_online
from simkivo_scheduler import load_config
from simkivo_scheduler.check import diagnose
from simkivo_scheduler.config import Config, KubeAccess, TransportConfig
from simkivo_scheduler.discover import probe, trust_host
from simkivo_scheduler.providers import ProviderError
from simkivo_scheduler.transport import CONNECTION_ERRORS, TransportError
from sqlalchemy import func, select

from . import autosim, health, logs, mcp
from . import backup as backups
from .audit import Audit, action_for, outcome_of, to_csv
from .audit import note as audit_note
from .auth import COOKIE, CSRF_HEADER, SESSION_TTL_S, Auth, load_secret, sso_session_s
from .autostop import AutoStop
from .chat import MCP, ChatService, chat_kinds, default_kind, default_model
from .cloud import CloudService
from .cluster_access import ClusterPolicy
from .cluster_monitor import ClusterMonitor
from .clusters import ClusterRegistry
from .db import ChatSession, ChatStore, Database, LlmUsage, Run, Study
from .events import Broker
from .oidc import OIDC, TXN_COOKIE, OIDCError, OIDCSettings
from .products import PRODUCTS
from .runner import Runner, _public
from .studies import Studies
from .terminal import TerminalError, TerminalService
from .tokens import DEFAULT_DAYS, TokenError, Tokens, refusal, required_scope

access_log = logging.getLogger("simkivo.access")
# GETs the dashboard repeats (lists, live state): logged at DEBUG when they succeed
QUIET_GETS = {"/api/runs", "/api/runs/{run_id}", "/api/runs/{run_id}/log", "/api/auth/me",
              "/api/events", "/api/operations", "/api/clusters", "/api/cloud", "/api/chats",
              "/api/chats/{chat_id}", "/api/products", "/api/studies", "/api/terminal/config",
              "/api/chat/config", "/api/cloud/servers/{name}/power", "/api/health",
              "/api/healthz", "/api/readyz"}
# never with an API token: tokens are made at a signed-in browser, terminals need the browser
# (approval decisions, .../decision, are refused too)
NO_TOKEN_PREFIXES = ("/api/tokens", "/api/terminal/", "/api/auth/")


class ChatMessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class ChatCreate(BaseModel):
    provider: str | None = None  # ollama | anthropic; default per SIMKIVO_LLM_MODE
    model: str | None = None


class ChatDecision(BaseModel):
    approved: bool
    note: str = ""


class RunCreate(BaseModel):
    product: str
    cluster: str
    params: dict = Field(default_factory=dict)
    options: dict = Field(default_factory=dict)
    ntasks: int = Field(4, ge=1, le=4096)
    label: str = ""
    walltime: str | None = Field(None, description="HH:MM:SS; omit for the product default")


class RunRestart(BaseModel):
    mode: str = Field("retry", pattern="^(retry|resume)$")
    walltime: str | None = None


class StudyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    product: str
    objectives: list[str] | None = None
    baseline_run_id: str | None = None
    description: str = Field("", max_length=4000)
    budget: dict | None = Field(None, description="{max_cost_usd, max_runs}; omit for the defaults")
    constraints: list[dict] | None = Field(None, description="limits on result KPIs: [{kpi, op '<=' or '>=', value}]")


class StudyPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    objectives: list[str] | None = None
    baseline_run_id: str | None = None
    description: str | None = Field(None, max_length=4000)
    status: str | None = None
    budget: dict | None = None  # null resets to the defaults
    constraints: list[dict] | None = None  # [] or null removes them


class TrialCreate(BaseModel):
    kind: str
    spec: dict = Field(default_factory=dict)
    parent_trial_id: str | None = None
    cluster: str = ""
    ntasks: int = Field(4, ge=1, le=4096)
    options: dict = Field(default_factory=dict)
    include_baseline: bool = False
    label: str = Field("", max_length=200)
    note: str = Field("", max_length=4000)
    array: bool = True  # several designs as one job array where the cluster allows it
    # of the preview (its answer's plan_id): refused when the trial would no longer be the same
    plan_id: str | None = Field(None, max_length=64)


class SurrogateCreate(BaseModel):
    kind: str = Field("gp", pattern="^(gp|nn|field-pod|field-nn)$",
                      description="gp: Gaussian processes (in the API); nn: neural-network ensemble (PyTorch, "
                      "locally or on SIMKIVO_SURROGATE_HOST); field-pod / field-nn: the surface pressure "
                      "field (POD + GP in the API / neural field on the worker)")


class SurrogatePredict(BaseModel):
    designs: list[dict] = Field(min_length=1, max_length=1000,
                                description="[{parameter: value} for every input of the surrogate]")


class ProgramImport(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=200_000, description="the AutoSim simulator (Python)")
    source: str = Field("", max_length=200, description="where it comes from, e.g. the AutoSim version id")
    studies: list[str] = Field(default_factory=list, description="more studies for the training data")
    include_unassigned: bool = Field(False, description="also runs outside any study (administrators)")
    condition: str | None = Field(None, description="only the runs of one condition (id in the study's conditions)")
    history: str = Field("csv", pattern="^(csv|series)$")
    dedup: str = Field("none", pattern="^(none|oldest)$")
    seed: int = 0
    split_labels: dict[str, str] | None = Field(None, description="{run id: train | val | test}; "
                                                "default: stratified by design group")
    scalars: list[str] | None = Field(None, description="the export's scalars in the order the program "
                                      "reads them (default: all)")


class ProgramApprove(BaseModel):
    acceptance_studies: list[str] = Field(min_length=1, description="studies of computed runs the "
                                          "training data does not contain")


class ProgramEnable(BaseModel):
    groups: list[str] | None = Field(None, description="the passing groups to enable (default: all of them; [] for none)")
    subgroups: list[str] | None = Field(None, description="passing subgroups to enable on their own, "
                                        "outside the groups enabled (a program made for one bead face)")


class ProgramDisable(BaseModel):
    groups: list[str] | None = Field(None, description="groups to take off (default, with no subgroups: all)")
    subgroups: list[str] | None = Field(None, description="subgroups to take off")


class ProgramPropose(BaseModel):
    n: int = Field(8, ge=1, le=50, description="designs to propose")
    pool: int = Field(20000, ge=1, le=50000, description="random designs to screen")
    seed: int = 1
    by: str = Field("disagreement", description="disagreement | gp_sd | novelty")
    random_fraction: float = Field(0.2, ge=0, le=1, description="share of the n drawn at random")


class FieldDesign(BaseModel):
    design: dict = Field(description="{parameter: value} for every input of the surrogate")


class SurrogateScreen(BaseModel):
    n: int = Field(20000, ge=1, le=100000, description="random designs inside the trained ranges")
    seed: int = 1
    top: int = Field(10, ge=1, le=30, description="best designs to return")
    base_run_id: str | None = Field(None, description="check product constraints on top of this run")


class UserRole(BaseModel):
    role: str = Field(pattern="^(admin|member)$")


class ChatShare(BaseModel):
    shared: bool


class StudyMember(BaseModel):
    type: str = Field(pattern="^(user|group)$")
    principal: str = Field(min_length=1, max_length=200)
    role: str = Field(pattern="^(viewer|editor)$")


class ClusterMemberIn(BaseModel):
    type: str = Field(pattern="^(user|group)$")
    principal: str = Field(min_length=1, max_length=200)
    role: str = Field(pattern="^(user|manager)$")


class ClusterAccessIn(BaseModel):
    restricted: bool = False
    members: list[ClusterMemberIn] = Field(default_factory=list, max_length=200)


class StudyMembers(BaseModel):
    members: list[StudyMember] = Field(default_factory=list, max_length=200)


class TrialPatch(BaseModel):
    label: str | None = Field(None, min_length=1, max_length=200)
    note: str | None = Field(None, max_length=4000)


class StudyRuns(BaseModel):
    run_ids: list[str] = Field(min_length=1, max_length=500)
    trial_id: str | None = None


class CloudSpec(BaseModel):
    kind: str = "azure-cyclecloud"
    spec: dict = Field(default_factory=dict)
    name: str | None = None  # the server to be created (resource names derive from it)


class CloudPlan(CloudSpec):
    what: str = Field("server", pattern="^(server|cluster)$")
    server: str | None = None  # for a cluster plan
    # a cluster planned together with a server that does not exist yet: that server's spec
    server_spec: dict | None = None


class CloudClusterCreate(BaseModel):
    name: str = Field(min_length=2, max_length=41)
    spec: dict = Field(default_factory=dict)
    deploy_solvers: bool = True  # copy the solver wrappers and install OpenCourant once it is up


class CloudCreate(CloudSpec):
    name: str = Field(min_length=2, max_length=41)
    # clusters to create on the server once it is ready (each its own operation)
    clusters: list[CloudClusterCreate] = Field(default_factory=list, max_length=4)




class TerminalTicket(BaseModel):
    cluster: str
    run_id: str | None = None
    node: str = Field("scheduler", pattern="^(scheduler|compute)$")
    admin_shell: bool = False  # administrators: the shared account of a cluster with personal ones


class TerminalAccountIn(BaseModel):
    linux_user: str | None = Field(None, max_length=64)  # None: Simkivo makes it (cloud clusters)


class TerminalAccountsIn(BaseModel):
    personal: bool


class DeploySolvers(BaseModel):
    opencourant: bool = True
    calculix: bool = False  # CalculiX + Python/numpy/scipy from conda-forge (~400 MB)
    su2: bool = False  # SU2 + its Python tools and Open MPI from conda-forge (~700 MB)


class ClusterIn(BaseModel):
    name: str = Field(min_length=2, max_length=41)
    config: dict


class ProbeIn(BaseModel):
    transport: TransportConfig
    scheduler: Literal["slurm", "pbs", "kubernetes"] | None = None  # None = whichever is there
    kubernetes: KubeAccess | None = None


class TrustIn(BaseModel):
    transport: TransportConfig
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/=]{20,60}$")


class JobTestIn(BaseModel):
    nodes: int | None = Field(None, ge=1, le=8)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=512)


class TokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(default_factory=lambda: ["read"], min_length=1, max_length=3)
    days: int = Field(DEFAULT_DAYS, ge=1, le=3650)


PUBLIC_PATHS = {"/api/health", "/api/healthz", "/api/readyz", "/api/auth/login", "/api/auth/config",
                "/api/auth/oidc/start", "/api/auth/oidc/callback"}


def current_user(request: Request) -> str:
    """Set by the auth middleware for every non-public request."""
    return request.state.user


UserDep = Annotated[str, Depends(current_user)]


def _script_json(value: str) -> str:
    """A string literal for a <script>: no character in it can end the script element."""
    return json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def create_app(data_dir: Path | None = None, clusters_path: str | None = None,
               runner_factory=None, llm_factory=None, cloud_loader=None, oidc_factory=None) -> FastAPI:
    data_dir = Path(data_dir or os.environ.get("SIMKIVO_DATA", "var"))
    data_dir.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            config = load_config(clusters_path or os.environ.get("SIMKIVO_CLUSTERS"))
        except FileNotFoundError:  # clusters can also be added on the Clusters page
            logging.getLogger(__name__).warning("no clusters.yaml found; starting without clusters")
            config = Config(clusters={})
        db = Database(f"sqlite:///{data_dir / 'simkivo.db'}")
        broker = Broker()
        runner = (runner_factory or Runner)(db, config, data_dir, broker)
        app.state.db, app.state.config, app.state.runner, app.state.broker = (
            db, config, runner, broker)
        chats = ChatService(ChatStore(db), runner, broker,
                            **({"provider_factory": llm_factory} if llm_factory else {}))
        app.state.chats = chats
        app.state.studies = Studies(db, runner)
        app.state.clusters = ClusterRegistry(db, config, data_dir, runner)
        app.state.cloud = CloudService(db, app.state.clusters, broker, data_dir,
                                       **({"loader": cloud_loader} if cloud_loader else {}))
        app.state.autostop = AutoStop(db, config, runner, broker)
        app.state.cloud.autostop = app.state.autostop
        runner.node_check = app.state.cloud.node_problems
        app.state.autostop.start()
        app.state.monitor = ClusterMonitor(db, config, runner, broker, autostop=app.state.autostop,
                                           every_s=float(os.environ.get("SIMKIVO_MONITOR_SECONDS", "60")))
        runner.placer.monitor = app.state.monitor  # cluster "auto" chooses from its readings
        runner.move_after_s = float(os.environ.get("SIMKIVO_MOVE_AFTER_SECONDS", "600"))
        if os.environ.get("SIMKIVO_MONITOR_SECONDS", "60") != "0" and not os.environ.get("PYTEST_CURRENT_TEST"):
            app.state.monitor.start()
        app.state.auth = Auth(db, load_secret(data_dir))
        app.state.studies.groups_of = app.state.auth.groups
        app.state.studies.users_in = app.state.auth.users_in
        auth = app.state.auth
        app.state.cluster_access = ClusterPolicy(
            db, auth.is_admin, auth.groups)

        def may_use(user: str, cluster: str) -> bool:
            # "local": runs from before logins existed have no user
            return not auth.is_disabled(user) and app.state.cluster_access.can_use(user, cluster)
        runner.may_use = may_use
        broker.readers = app.state.studies.readers
        chats.groups_of = app.state.auth.groups
        # SIMKIVO_AUTH: password | oidc | both (default: both when OIDC is configured)
        oidc_settings = OIDCSettings.from_env()
        app.state.oidc = (oidc_factory or OIDC)(oidc_settings, load_secret(data_dir)) if oidc_settings else None
        app.state.auth_mode = os.environ.get("SIMKIVO_AUTH") or ("both" if oidc_settings else "password")
        app.state.terminal = TerminalService(db, config, app.state.clusters, runner,
                                             app.state.auth, data_dir, cloud=app.state.cloud,
                                             autostop=app.state.autostop)
        app.state.terminal.may_use = may_use
        app.state.cloud.on_cluster_created = app.state.terminal.cluster_created
        app.state.cloud.on_server_deleted = app.state.terminal.logins.forget_server
        app.state.terminal.start()

        def forget_cluster(name: str) -> None:
            app.state.cluster_access.forget(name)
            app.state.terminal.accounts.forget_cluster(name)
        app.state.clusters.on_delete = forget_cluster
        app.state.audit = Audit(db)
        app.state.tokens = Tokens(db)
        app.state.data_dir = data_dir
        app.state.ready_cache = None
        chats.audit = app.state.audit
        runner.resume_all()
        app.state.studies.surrogates.interrupted()
        app.state.studies.programs.interrupted()
        # chats interrupted by a restart are not resumable mid-turn
        for c in chats.store.all_with_status("thinking"):
            chats.store.update(c.id, status="error")
        background = [asyncio.create_task(_purge_audit(app.state.audit))]
        if backups.interval_hours() > 0 and not os.environ.get("PYTEST_CURRENT_TEST"):
            background.append(asyncio.create_task(backups.periodic(
                data_dir / "simkivo.db", backups.backup_dir(data_dir), app.state.audit)))
        yield
        for t in background:
            t.cancel()
        await chats.close()
        await app.state.terminal.close()
        await app.state.autostop.close()
        await app.state.monitor.close()
        await app.state.cloud.close()
        await runner.close()

    docs = os.environ.get("SIMKIVO_API_DOCS", "1") != "0"
    app = FastAPI(title="Simkivo API", version=mcp.SERVER_VERSION, lifespan=lifespan,
                  docs_url="/api/docs" if docs else None, redoc_url=None,
                  openapi_url="/api/openapi.json" if docs else None,
                  description="Runs, studies, clusters and the chat assistant. Sign in to the "
                              "dashboard, or send `Authorization: Bearer <API token>` (tokens: "
                              "dashboard > API tokens). MCP clients use `/api/mcp`.")

    def _client(request: Request) -> str:
        # the dashboard proxy forwards the browser address
        fwd = request.headers.get("x-forwarded-for", "")
        return fwd.split(",")[0].strip() or (request.client.host if request.client else "?")

    def _authenticate(request: Request) -> JSONResponse | None:
        """Session cookie, else API token. Sets request.state.user / token / via."""
        path = request.url.path
        request.state.token = None
        request.state.via = "web"
        if not path.startswith("/api/") or path in PUBLIC_PATHS:
            return None
        user = request.app.state.auth.verify(request.cookies.get(COOKIE))
        bearer = request.headers.get("authorization", "")
        if user is None and bearer.lower().startswith("bearer "):
            try:
                ident = request.app.state.tokens.verify(bearer[7:].strip())
            except TokenError as e:
                status, detail = refusal(e.reason)
                return JSONResponse({"detail": detail}, status_code=status,
                                    headers={"WWW-Authenticate": "Bearer"} if status == 401 else None)
            u = request.app.state.auth.get_user(ident.user)
            # refusals below are recorded as this token's user
            request.state.user, request.state.via = ident.user, "token"
            logs.set_context(actor=ident.user, via="token")
            if u is None:
                return JSONResponse({"detail": "the token's user no longer exists"}, status_code=401)
            stopped = ("disabled" if u.disabled_at is not None
                       else "idle" if request.app.state.auth.tokens_paused(u) else None)
            if stopped:
                status, detail = refusal(stopped)
                return JSONResponse({"detail": detail}, status_code=status,
                                    headers={"WWW-Authenticate": "Bearer"})
            if (path.startswith(NO_TOKEN_PREFIXES) and path != "/api/auth/me") or path.endswith("/decision"):
                # approvals are a person's decision at the dashboard: a script or MCP client
                # holding a token must not approve its own requests
                return JSONResponse({"detail": "not available with an API token"}, status_code=403)
            need = "read" if path == "/api/mcp" else required_scope(request.method, path)
            if not mcp._has(ident.scopes, need) or (need == "admin" and u.role != "admin"):
                return JSONResponse({"detail": f"this token lacks the {need} scope"}, status_code=403)
            request.state.token = ident
            request.state.via = "mcp" if path == "/api/mcp" else "token"
            user = ident.user
        if user is None:
            return JSONResponse({"detail": "login required"}, status_code=401)
        request.state.user = user
        return None

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        """Request id and log context, authentication, CSRF, access log and audit trail."""
        started = time.monotonic()
        rid = logs.new_request_id(request.headers.get("x-request-id"))
        ctx = logs.set_context(request_id=rid, client=_client(request), actor=None, via=None)
        response: Response | None = None
        try:
            response = _authenticate(request)
            if response is None:
                logs.set_context(actor=getattr(request.state, "user", None), via=request.state.via)
                # a token request carries no cookie, so it cannot be a cross-site forgery
                if (request.method not in ("GET", "HEAD", "OPTIONS") and request.state.token is None
                        and request.headers.get(CSRF_HEADER) != "1"):
                    response = JSONResponse({"detail": f"missing {CSRF_HEADER} header"}, status_code=403)
                else:
                    response = await call_next(request)
            return response
        finally:
            status = response.status_code if response is not None else 500
            if response is not None:
                response.headers["X-Request-ID"] = rid
            if request.url.path.startswith("/api/"):
                _after(request, status, started)
            logs.reset_context(ctx)

    def _match(request: Request) -> APIRoute | None:
        """The route of a request refused before routing (for its log and audit names)."""
        from starlette.routing import Match

        for r in request.app.router.routes:
            if isinstance(r, APIRoute) and r.matches(request.scope)[0] == Match.FULL:
                request.scope["path_params"] = r.matches(request.scope)[1].get("path_params", {})
                return r
        return None

    def _after(request: Request, status: int, started: float) -> None:
        route = request.scope.get("route") or _match(request)
        template = route.path if isinstance(route, APIRoute) else request.url.path
        ms = round((time.monotonic() - started) * 1000)
        quiet = request.method == "GET" and status < 400 and template in QUIET_GETS
        access_log.log(logging.DEBUG if quiet else logging.INFO if status < 500 else logging.WARNING,
                       "%s %s %d %d ms", request.method, request.url.path, status, ms,
                       extra={"event": "http.request", "method": request.method,
                              "path": request.url.path, "route": template, "status": status,
                              "duration_ms": ms,
                              "user_agent": request.headers.get("user-agent", "")[:120]})
        action = action_for(request.method, template)
        if action is None or not hasattr(request.app.state, "audit"):
            return
        params = dict(request.scope.get("path_params") or {})
        extra = dict(getattr(request.state, "audit", {}))
        target_id = extra.pop("target_id", None) or next(iter(params.values()), None)
        rest = {k: v for k, v in params.items() if v != target_id}
        if status == 401 and not getattr(request.state, "user", None):
            return  # not signed in: nothing was attempted as anyone
        request.app.state.audit.record(
            action, target_type=action.split(".")[0] if "." in action else None,
            target_id=target_id, outcome=outcome_of(status), status=status,
            **({"params": rest} if rest else {}), **extra)

    def _secure(request: Request) -> bool:
        return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"

    @app.get("/api/auth/config")
    def auth_config(request: Request) -> dict:
        """What the login page offers."""
        oidc, mode = request.app.state.oidc, request.app.state.auth_mode
        return {"password": mode in ("password", "both") or oidc is None,
                "oidc": {"name": oidc.s.name} if oidc and mode in ("oidc", "both") else None}

    @app.get("/api/auth/oidc/start")
    async def oidc_start(request: Request, next: str = "/") -> Response:
        oidc = request.app.state.oidc
        if oidc is None or request.app.state.auth_mode == "password":
            raise HTTPException(404, "single sign-on is not configured")
        try:
            url, txn = await oidc.start(next)
        except (OIDCError, httpx.HTTPError) as e:
            raise HTTPException(502, f"single sign-on: {e}") from e
        r = RedirectResponse(url, status_code=302)
        # Lax: the provider sends the browser back with a cross-site redirect
        r.set_cookie(TXN_COOKIE, txn, max_age=600, httponly=True, secure=_secure(request),
                     samesite="lax", path="/api/auth/oidc")
        return r

    @app.get("/api/auth/oidc/callback")
    async def oidc_callback(request: Request, code: str | None = None, state: str | None = None,
                            error: str | None = None,
                            error_description: str | None = None) -> Response:
        oidc = request.app.state.oidc
        if oidc is None:
            raise HTTPException(404, "single sign-on is not configured")
        try:
            ident, next_path = await oidc.finish(code, state, request.cookies.get(TXN_COOKIE), error,
                                                error_description)
            user = request.app.state.auth.login_oidc(ident)
        except (OIDCError, PermissionError, httpx.HTTPError) as e:
            detail = getattr(e, "detail", "")
            logging.getLogger(__name__).warning("single sign-on failed: %s%s", e, f" [{detail}]" if detail else "")
            request.app.state.audit.record("auth.login", via="web", outcome="denied", method="oidc",
                                           error=str(e)[:300], **({"provider": detail} if detail else {}))
            r = RedirectResponse("/login?error=" + quote(str(e)[:200]), status_code=302)
            r.delete_cookie(TXN_COOKIE, path="/api/auth/oidc")
            return r
        logging.getLogger(__name__).info("single sign-on: %s (%s) as %s", ident.email, ident.subject, user.id)
        request.app.state.audit.record("auth.login", actor=user.id, via="web", target_type="user",
                                       target_id=user.id, method="oidc")
        # a same-site page moves on, so the Strict session cookie goes with the next request
        r = HTMLResponse('<!doctype html><meta charset="utf-8"><title>Simkivo</title>'
                         f'<script>location.replace({_script_json(next_path)})</script>'
                         f'<a href="{html.escape(next_path)}">Continue</a>')
        r.set_cookie(COOKIE, request.app.state.auth.issue(user, sso_session_s()), max_age=sso_session_s(), httponly=True,
                     secure=_secure(request), samesite="strict", path="/")
        r.delete_cookie(TXN_COOKIE, path="/api/auth/oidc")
        return r

    @app.post("/api/auth/login")
    def login(body: LoginIn, request: Request, response: Response) -> dict:
        auth: Auth = request.app.state.auth
        if request.app.state.auth_mode == "oidc" and request.app.state.oidc is not None:
            raise HTTPException(403, "sign in with single sign-on")
        client = _client(request)
        audit = request.app.state.audit
        if auth.throttled(client):
            audit.record("auth.login", actor=body.username, outcome="denied", status=429,
                         method="password", reason="throttled")
            raise HTTPException(429, "too many failed attempts; wait 10 minutes")
        token = auth.login(client, body.username, body.password)
        if token is None:
            audit.record("auth.login", actor=body.username, outcome="denied", status=401,
                         method="password")
            raise HTTPException(401, "wrong username or password")
        audit.record("auth.login", actor=body.username, target_type="user", target_id=body.username,
                     status=200, method="password")
        response.set_cookie(COOKIE, token, max_age=SESSION_TTL_S, httponly=True, secure=_secure(request),
                            samesite="strict", path="/")
        return {"user": body.username}

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict:
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(request: Request) -> dict:
        u = request.app.state.auth.get_user(request.state.user)
        return {"user": u.id, "name": u.display_name or u.id, "email": u.email, "role": u.role,
                "sso": bool(u.oidc_subject)}

    def get_run(run_id: str, request: Request, user: UserDep) -> Run:
        """A run the user may read: their own, or one in a study shared with them."""
        try:
            return request.app.state.studies.readable_run(user, run_id)
        except ValueError:
            raise HTTPException(404, "run not found") from None

    RunDep = Annotated[Run, Depends(get_run)]

    def run_for_change(request: Request, run: Run, user: str, owner_only: bool = False) -> None:
        """Cancel and retry: the run's owner, or an editor of its study. Delete: the owner."""
        if run.owner_id == user:
            return
        if not owner_only and run.study_id:
            svc = request.app.state.studies
            with request.app.state.db.session() as s:
                st = s.get(Study, run.study_id)
            if st is not None and svc.role(user, st) in ("owner", "editor"):
                return
        raise HTTPException(403, f"run {run.label!r} belongs to {run.owner_id}; "
                                 + ("only they can delete it" if owner_only
                                    else "this needs an editor of its study"))

    @app.get("/api/health", include_in_schema=False)
    def health_legacy() -> dict:
        return {"ok": True}

    @app.get("/api/healthz")
    def healthz() -> dict:
        """Liveness: the process answers."""
        return {"ok": True, "version": mcp.SERVER_VERSION}

    @app.get("/api/readyz")
    async def readyz(request: Request) -> JSONResponse:
        """Readiness: database and free space (503 if not); clusters and LLM providers are
        reported as degraded. Details for signed-in users only. Cached for 30 s."""
        st = request.app.state
        cached = st.ready_cache
        if cached is None or time.monotonic() - cached[0] > 30:
            checks = [health.check_db(st.db), health.check_disk(st.data_dir)]
            optional = list(await health.check_llm(timeout=3))

            async def one(name: str) -> list[health.Check]:
                cs = st.autostop.status(name)
                return await health.check_cluster(name, st.runner.cluster(name),
                                                  cloud_state=cs["state"] if cs else None, timeout=5,
                                                  cfg=st.config.clusters[name])

            for res in await asyncio.gather(*(one(n) for n in st.config.clusters),
                                            return_exceptions=True):
                optional += res if isinstance(res, list) else [
                    health.Check("cluster", "warn", f"{type(res).__name__}: {res}"[:200])]
            cached = st.ready_cache = (time.monotonic(), checks, optional)
        _, checks, optional = cached
        ready = health.worst(checks) != "fail"
        status = ("ready" if health.worst(optional) == "ok" else "degraded") if ready else "not_ready"
        signed_in = st.auth.verify(request.cookies.get(COOKIE)) is not None
        body = {"status": status, "version": mcp.SERVER_VERSION,
                "checks": [c.to_dict() if signed_in else {"name": c.name, "status": c.status}
                           for c in checks + optional]}
        return JSONResponse(body, status_code=200 if ready else 503)

    def require_admin(request: Request, user: UserDep) -> str:
        u = request.app.state.auth.get_user(user)
        if u is None or u.role != "admin":
            raise HTTPException(403, "administrators only")
        return user

    AdminDep = Annotated[str, Depends(require_admin)]

    def _access(request: Request):
        return request.app.state.cluster_access

    def _need(request: Request, user: str, name: str, need: str = "user") -> str:
        """The user's role on a cluster, or 404 (may not use it, or no such cluster) / 403."""
        if name not in request.app.state.config.clusters:
            raise HTTPException(404, "cluster not found")
        try:
            return _access(request).require(user, name, need)
        except KeyError as e:
            raise HTTPException(404, "cluster not found") from e
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e

    @app.get("/api/clusters")
    def clusters(request: Request, user: UserDep) -> list[dict]:
        acc = _access(request)
        roles = {n: acc.role(user, n) for n in request.app.state.config.clusters}
        reg = request.app.state.clusters
        changed = reg.changed_at()
        return [{"name": n, "role": roles[n], "restricted": acc.get(n)["restricted"],
                 "scheduler": c.scheduler, "provider": c.provider,
                 "description": c.description, "defaults": c.defaults.model_dump(),
                 "host": getattr(c.transport, "host", "local"),
                 "price_per_core_hour": c.price_per_core_hour,
                 "max_tasks_per_node": c.max_tasks_per_node, "max_nodes": c.max_nodes,
                 "solvers": c.solvers,
                 "source": reg.source(n),
                 "last_check": reg.checks.get(n), "changed_at": changed.get(n),
                 "auto_stop_idle_minutes": c.auto_stop_idle_minutes,
                 # cloud clusters: last seen state and idle time (None on-premises)
                 "cloud_status": request.app.state.autostop.status(n),
                 # what the cluster can take now (cluster monitor)
                 "load": request.app.state.monitor.state(n).to_dict(),
                 "terminals": request.app.state.terminal.open_counts().get(n, 0)}
                for n, c in request.app.state.config.clusters.items() if roles[n] is not None]

    @app.get("/api/clusters/load")
    def clusters_load(request: Request, user: UserDep) -> list[dict]:
        """For each cluster the user may use: nodes, free CPUs and ranks, waiting jobs, Simkivo's
        active runs, installed solvers, as last read by the cluster monitor."""
        acc, mon = _access(request), request.app.state.monitor
        return [mon.state(n).to_dict() for n in request.app.state.config.clusters if acc.role(user, n) is not None]

    @app.post("/api/clusters/{name}/load")
    async def refresh_cluster_load(name: str, request: Request, user: UserDep) -> dict:
        """Read the cluster now (and its installed solvers)."""
        _need(request, user, name, "user")
        return (await request.app.state.monitor.refresh(name, solvers=True)).to_dict()

    @app.get("/api/clusters/{name}/events")
    def cluster_events(name: str, request: Request, user: UserDep, limit: int = 100) -> list[dict]:
        """Changes the monitor saw on this cluster, newest first."""
        _need(request, user, name, "user")
        return request.app.state.monitor.events(name, min(max(limit, 1), 1000))

    @app.get("/api/clusters/{name}/access")
    def cluster_access(name: str, request: Request, user: UserDep) -> dict:
        """Who may use and manage the cluster (its managers and administrators)."""
        _need(request, user, name, "manager")
        return _access(request).get(name)

    @app.put("/api/clusters/{name}/access")
    def set_cluster_access(name: str, body: ClusterAccessIn, request: Request, user: UserDep) -> dict:
        _need(request, user, name, "manager")
        audit_note(request, restricted=body.restricted,
                   members=[f"{m.type}:{m.principal}:{m.role}" for m in body.members])
        try:
            return _access(request).set(user, name, body.restricted,
                                        [m.model_dump() for m in body.members])
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    def _registry_call(fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        except KeyError as e:
            raise HTTPException(404, str(e).strip("'\"")) from e
        except ValidationError as e:
            raise HTTPException(422, e.errors(include_url=False)) from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.get("/api/clusters/{name}/config")
    def cluster_config(name: str, request: Request, user: UserDep) -> dict:
        """The full settings (for editing). Holds paths and host names, never key material."""
        _need(request, user, name, "manager")
        reg = request.app.state.clusters
        source = _registry_call(reg.source, name)
        rec = reg.record(name)
        return {"name": name, "source": source,
                "config": request.app.state.config.clusters[name].model_dump(mode="json"),
                "cloud": rec.cloud if rec else None}

    # --- cloud servers and operations ----------------------------------------------------

    def _cloud(request: Request) -> CloudService:
        return request.app.state.cloud

    @app.get("/api/cloud")
    async def cloud_info(request: Request) -> dict:  # async: it starts background work
        """Installed provisioners with their input schemas, and the servers."""
        out = []
        for kind in CloudService.kinds():
            try:
                p = _cloud(request).provisioner(kind)
                if hasattr(p, "warm"):  # slow cloud lookups start now, before the first check
                    _cloud(request).spawn(p.warm("japaneast"))
                out.append({"kind": kind, "title": p.title, "server_schema": p.schema("server"),
                            "cluster_schema": p.schema("cluster")})
            except Exception:
                logging.getLogger(__name__).exception("cloud provisioner %s failed to load", kind)
        return {"provisioners": out, "servers": [x.to_dict() for x in _cloud(request).servers()]}

    @app.get("/api/cloud/accounts")
    async def cloud_accounts(request: Request, _: AdminDep, kind: str = "azure-cyclecloud") -> list[dict]:
        """Subscriptions the server's cloud login can use (for the wizard to choose from)."""
        p = _registry_call(_cloud(request).provisioner, kind)
        try:
            return await p.accounts()
        except Exception as e:  # not logged in: shown in the wizard
            raise HTTPException(422, str(e)) from e

    @app.post("/api/cloud/preflight")
    async def cloud_preflight(body: CloudSpec, request: Request, _: AdminDep) -> list[dict]:
        """Read-only checks (login, permissions, quota, terms)."""
        p = _registry_call(_cloud(request).provisioner, body.kind)
        try:
            checks = await p.preflight(body.spec, body.name)
        except (ValidationError, ValueError) as e:
            raise HTTPException(422, str(e)) from e
        return [vars(c) for c in checks]

    @app.post("/api/cloud/plan")
    async def cloud_plan(body: CloudPlan, request: Request, _: AdminDep) -> dict:
        """What would be created and what it costs per hour, for the user to approve."""
        svc = _cloud(request)
        server = None
        if body.what == "cluster" and body.server_spec is not None:
            # planned before its server exists: what matters are its region and subscription
            sp = body.server_spec
            server = {"name": sp.get("name") or "new", "region": sp.get("region", "japaneast"),
                      "subscription_id": sp.get("subscription_id")}
        elif body.what == "cluster":
            srv = _registry_call(svc.server, body.server or "")
            body.kind, server = srv.kind, {**srv.record, "name": srv.name}
        p = _registry_call(svc.provisioner, body.kind)
        try:
            return (await p.plan(body.what, body.spec, server, body.name)).to_dict()
        except ValidationError as e:
            raise HTTPException(422, e.errors(include_url=False)) from e

    @app.post("/api/cloud/servers", status_code=202)
    async def cloud_create_server(body: CloudCreate, request: Request, user: AdminDep) -> dict:
        audit_note(request, target_id=body.name, kind=body.kind,
                   clusters=[c.name for c in body.clusters])
        return _registry_call(_cloud(request).create_server, user, body.kind, body.name,
                              body.spec, [c.model_dump() for c in body.clusters],
                              request.app.state.runner).to_dict()

    @app.get("/api/cloud/servers/{name}/power")
    async def cloud_server_power(name: str, request: Request) -> dict:
        try:
            return {"power": await _cloud(request).server_power(name)}
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        except Exception:
            logging.getLogger(__name__).warning("power state of %s failed", name, exc_info=True)
            return {"power": "unknown"}

    @app.post("/api/cloud/servers/{name}/start", status_code=202)
    async def cloud_server_start(name: str, request: Request, user: AdminDep) -> dict:
        return _registry_call(_cloud(request).server_power_op, user, name, "start",
                              request.app.state.runner).to_dict()

    @app.post("/api/cloud/servers/{name}/stop", status_code=202)
    async def cloud_server_stop(name: str, request: Request, user: AdminDep) -> dict:
        """Stops the server's clusters first, then deallocates its VM."""
        return _registry_call(_cloud(request).server_power_op, user, name, "stop",
                              request.app.state.runner).to_dict()

    @app.post("/api/cloud/servers/{name}/node-image", status_code=202)
    async def cloud_build_image(name: str, request: Request, user: AdminDep) -> dict:
        """Build the server's node image (OpenFOAM preinstalled) for clusters created later."""
        return _registry_call(_cloud(request).build_image, user, name).to_dict()

    @app.delete("/api/cloud/servers/{name}", status_code=202)
    async def cloud_delete_server(name: str, request: Request, user: AdminDep) -> dict:
        return _registry_call(_cloud(request).delete_server, user, name).to_dict()

    @app.post("/api/cloud/servers/{name}/clusters", status_code=202)
    async def cloud_create_cluster(name: str, body: CloudClusterCreate, request: Request,
                                   user: AdminDep) -> dict:
        audit_note(request, target_id=body.name, server=name)
        return _registry_call(_cloud(request).create_cluster, user, name, body.name,
                              body.spec, request.app.state.runner, body.deploy_solvers).to_dict()

    @app.delete("/api/cloud/clusters/{name}", status_code=202)
    async def cloud_delete_cluster(name: str, request: Request, user: AdminDep) -> dict:
        return _registry_call(_cloud(request).delete_cluster, user, name).to_dict()

    @app.get("/api/clusters/{name}/disks")
    async def cluster_disks(name: str, request: Request, user: UserDep) -> list[dict]:
        """A cloud cluster's disks as the cloud lists them (read only)."""
        _need(request, user, name)
        try:
            return await _cloud(request).cluster_disks(name)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        except Exception:
            logging.getLogger(__name__).warning("disks of %s: listing failed", name, exc_info=True)
            return []

    @app.post("/api/clusters/{name}/deploy-solvers", status_code=202)
    async def cluster_deploy_solvers(name: str, request: Request, user: UserDep,
                                     body: DeploySolvers | None = None) -> dict:
        """Copy the solver wrappers to the cluster (and install OpenCourant / CalculiX) as an operation."""
        _need(request, user, name, "manager")
        b = body or DeploySolvers()
        return _registry_call(_cloud(request).deploy_solvers, user, name, request.app.state.runner,
                              b.opencourant, b.calculix, b.su2).to_dict()

    @app.post("/api/clusters/{name}/test-job", status_code=202)
    async def cluster_test_job(name: str, request: Request, user: UserDep,
                               body: JobTestIn | None = None) -> dict:
        """Run a small job (at most 5 minutes): MPI across nodes and the solvers on compute nodes."""
        _need(request, user, name, "manager")
        return _registry_call(_cloud(request).test_job, user, name, request.app.state.runner,
                              (body or JobTestIn()).nodes).to_dict()

    @app.post("/api/clusters/{name}/{action}", status_code=202)
    async def cluster_power(name: str, action: str, request: Request, user: UserDep) -> dict:
        if action not in ("start", "stop"):
            raise HTTPException(404, "unknown action")
        _need(request, user, name, "manager")
        return _registry_call(_cloud(request).power, user, name, action,
                              request.app.state.runner).to_dict()

    def _term(request: Request) -> TerminalService:
        return request.app.state.terminal

    @app.get("/api/terminal/config")
    def terminal_config(request: Request, user: UserDep) -> dict:
        return _term(request).info(user)

    @app.post("/api/terminal/tickets", status_code=201)
    async def terminal_ticket(body: TerminalTicket, request: Request, user: UserDep) -> dict:
        audit_note(request, target_id=body.cluster, run_id=body.run_id,
                   admin_shell=body.admin_shell)
        try:
            t = await _term(request).ticket(user, body.cluster, body.run_id, body.node, body.admin_shell)
        except TerminalError as e:
            raise HTTPException(e.status, str(e)) from e
        audit_note(request, linux_user=t["user"])
        return t

    @app.get("/api/terminal/accounts/{cluster}")
    def terminal_account(cluster: str, request: Request, user: UserDep) -> dict:
        """Your account on a cluster with personal terminal accounts, and the key line for it."""
        try:
            return _term(request).account(user, cluster)
        except TerminalError as e:
            raise HTTPException(e.status, str(e)) from e

    @app.put("/api/terminal/accounts/{cluster}")
    async def terminal_register(cluster: str, body: TerminalAccountIn, request: Request,
                                user: UserDep) -> dict:
        """Name your account on the cluster; without a name, Simkivo makes one (cloud clusters)."""
        audit_note(request, linux_user=body.linux_user)
        try:
            return await _term(request).register(user, cluster, (body.linux_user or "").strip() or None)
        except TerminalError as e:
            raise HTTPException(e.status, str(e)) from e

    @app.post("/api/terminal/accounts/{cluster}/test")
    async def terminal_test_account(cluster: str, request: Request, user: UserDep) -> dict:
        """Log in as your registered account; terminals open with it once this succeeds."""
        try:
            return await _term(request).test_account(user, cluster)
        except TerminalError as e:
            raise HTTPException(e.status, str(e)) from e

    @app.delete("/api/terminal/accounts/{cluster}", status_code=204)
    def terminal_remove_account(cluster: str, request: Request, user: UserDep) -> None:
        if not _term(request).remove_account(user, cluster):
            raise HTTPException(404, "no account registered")

    @app.put("/api/clusters/{name}/terminal-accounts")
    def cluster_terminal_accounts(name: str, body: TerminalAccountsIn, request: Request,
                                  user: AdminDep) -> dict:
        """Open the cluster's terminals as each person's own account, or as the shared one."""
        _need(request, user, name, "admin")
        audit_note(request, personal=body.personal)
        try:
            _term(request).set_personal(user, name, body.personal)
        except TerminalError as e:
            raise HTTPException(e.status, str(e)) from e
        return {"personal": body.personal}

    @app.websocket("/api/terminal/ws")
    async def terminal_ws(ws: WebSocket) -> None:
        await ws.app.state.terminal.serve(ws, COOKIE)

    @app.get("/api/terminal/sessions")
    def terminal_sessions(request: Request, user: UserDep) -> list[dict]:
        return [t.to_dict() for t in _term(request).sessions(user)]

    @app.get("/api/terminal/sessions/{sid}/recording")
    def terminal_recording(sid: str, request: Request, user: UserDep) -> FileResponse:
        try:
            path = _term(request).recording(user, sid)
        except TerminalError as e:
            raise HTTPException(e.status, str(e)) from e
        return FileResponse(path, media_type="application/x-asciicast",
                            filename=f"simkivo-terminal-{sid}.cast")

    @app.get("/api/operations")
    def list_operations(request: Request, user: UserDep) -> list[dict]:
        return [o.to_dict() for o in _cloud(request).operations(user)]

    @app.get("/api/operations/{op_id}")
    def read_operation(op_id: str, request: Request, user: UserDep) -> dict:
        return _registry_call(_cloud(request).operation, user, op_id).to_dict()

    @app.post("/api/cluster-connect/probe")
    async def cluster_probe(body: ProbeIn, request: Request, _: AdminDep) -> dict:
        """Connect to a cluster that is not registered yet and report its scheduler, queues and
        node sizes, the host key to confirm, or why it failed. Changes nothing."""
        _registry_call(request.app.state.clusters.check_paths, body.transport)
        return await probe(body.transport, body.scheduler, access=body.kubernetes)

    @app.post("/api/cluster-connect/trust")
    async def cluster_trust(body: TrustIn, request: Request, _: AdminDep) -> dict:
        """Add the confirmed host key (by fingerprint) to known_hosts."""
        _registry_call(request.app.state.clusters.check_paths, body.transport)
        if body.transport.type != "ssh":
            raise HTTPException(422, "only SSH clusters have host keys")
        audit_note(request, target_id=body.transport.host, fingerprint=body.fingerprint)
        try:
            return (await trust_host(body.transport, body.fingerprint)).to_dict()
        except (ValueError, TransportError) as e:
            raise HTTPException(422, str(e)) from e

    @app.post("/api/clusters", status_code=201)
    async def add_cluster(body: ClusterIn, request: Request, _: AdminDep) -> dict:
        _registry_call(request.app.state.clusters.add, body.name, body.config)
        return {"name": body.name, "source": "db"}

    @app.put("/api/clusters/{name}")
    async def update_cluster(name: str, body: ClusterIn, request: Request, user: UserDep) -> dict:
        role = _need(request, user, name, "manager")
        if body.name != name:
            raise HTTPException(422, "renaming a cluster is not supported")
        _registry_call(request.app.state.clusters.update, name, body.config, admin=role == "admin")
        return {"name": name, "source": "db"}

    @app.delete("/api/clusters/{name}", status_code=204)
    async def delete_cluster(name: str, request: Request, _: AdminDep) -> None:
        _registry_call(request.app.state.clusters.delete, name)

    def _cluster(request: Request, name: str):
        if name not in request.app.state.config.clusters:
            raise HTTPException(404, "cluster not found")
        return request.app.state.runner.cluster(name)

    @app.get("/api/clusters/{name}/check")
    async def cluster_check(name: str, request: Request, user: UserDep) -> list[dict]:
        _need(request, user, name)
        """Readiness diagnosis (connection, scheduler, queue, workdir, solvers, MPI)."""
        reg = request.app.state.clusters
        cfg = request.app.state.config.clusters.get(name)
        items = await diagnose(_cluster(request, name))
        if request.app.state.config.clusters.get(name) is cfg:  # not changed or removed meanwhile
            reg.note_check(name, items)
        return [i.to_dict() for i in items]

    @app.get("/api/clusters/{name}/state")
    async def cluster_state(name: str, request: Request, user: UserDep) -> dict:
        """Provider state: always READY on-prem; head node / fleet for cloud clusters."""
        _need(request, user, name)
        try:
            return await _cluster(request, name).provider.detail()
        except (ProviderError, ValueError):
            # details (CLI output, endpoints) stay in the server log, not in the response
            logging.getLogger(__name__).warning("cluster %s: provider state failed", name, exc_info=True)
            return {"state": "UNKNOWN",
                    "error": f"could not read the cloud state; see the API log or run "
                             f"`simkivo cluster-status {name}` on the server"}

    @app.get("/api/products")
    def products() -> list[dict]:
        return [p.describe() for p in PRODUCTS.values()]

    @app.post("/api/runs", status_code=201)
    async def create_run(body: RunCreate, request: Request,
                         user: UserDep) -> dict:
        try:  # validated before queueing so the user gets the error right away
            run = request.app.state.runner.create(
                user, body.product, body.cluster, body.params, body.options, body.ntasks, body.label,
                walltime=body.walltime)
        except ValidationError as e:
            raise HTTPException(422, e.errors(include_url=False)) from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        audit_note(request, target_id=run.id, product=body.product, cluster=body.cluster,
                   ntasks=body.ntasks, label=body.label)
        return _public(run)

    @app.get("/api/runs")
    def list_runs(request: Request, user: UserDep, product: str | None = None,
                  study_id: str | None = None, limit: int = 500) -> list[dict]:
        """The user's runs; with study_id, all runs of that study if the user may read it."""
        owner: str | None = user
        if study_id:
            try:
                _studies(request).get(user, study_id)
                owner = None
            except KeyError:
                pass  # not shared: just the user's own runs with that id (none)
        return [_public(r) for r in request.app.state.db.list(
            owner, product, max(1, min(limit, 5000)), study_id=study_id)]

    @app.get("/api/runs/{run_id}")
    def read_run(run: RunDep) -> dict:
        return _public(run)

    @app.post("/api/runs/{run_id}/cancel")
    async def cancel_run(request: Request, run: RunDep, user: UserDep) -> dict:
        run_for_change(request, run, user)
        try:
            return _public(await request.app.state.runner.cancel(run.id))
        except CONNECTION_ERRORS as e:
            logging.getLogger(__name__).warning("run %s: not cancelled: %s", run.id, e)
            raise HTTPException(502, f"the cluster did not take the cancellation, try again: {e}") from e

    @app.post("/api/runs/{run_id}/refetch")
    async def refetch_run(request: Request, run: RunDep, user: UserDep) -> dict:
        """Copy and evaluate the results of a FAILED or ERROR run again, e.g. after the connection
        to the cluster was lost. No new job."""
        run_for_change(request, run, user)
        try:
            return _public(request.app.state.runner.refetch(run.id))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.post("/api/runs/{run_id}/restart", status_code=201)
    async def restart_run(body: RunRestart, request: Request, run: RunDep, user: UserDep) -> dict:
        """retry = a fresh case and job; resume = the same job directory, from its last
        checkpoint (products whose script can continue)."""
        run_for_change(request, run, user)
        try:
            request.app.state.runner.require_cluster(user, run.cluster)
            if run.study_id:  # the new run counts against the study's budget
                svc = _studies(request)
                svc.check_budget(user, svc.get(user, run.study_id, "edit"), run.cluster, run.ntasks, 1,
                                 body.walltime or run.walltime)
            return _public(request.app.state.runner.restart(run.id, body.mode, body.walltime))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.delete("/api/runs/{run_id}", status_code=204)
    async def delete_run(request: Request, run: RunDep, user: UserDep, cluster_files: bool = False) -> None:
        """Deletes the run and its local results. With cluster_files also its job directory on the
        cluster (kept while another run uses it); if that fails, nothing is deleted."""
        run_for_change(request, run, user, owner_only=True)
        if not run.is_terminal:
            raise HTTPException(409, "cancel the run first")
        if cluster_files:
            try:
                removed = await request.app.state.runner.delete_job_dir(run)
            except ValueError as e:
                raise HTTPException(409, str(e)) from e
            except CONNECTION_ERRORS as e:
                logging.getLogger(__name__).warning("run %s: job directory not deleted: %s", run.id, e)
                raise HTTPException(502, f"the job directory could not be deleted, and the run was kept: {e}") from e
            audit_note(request, job_dir=run.workdir if removed else None)
            now = request.app.state.db.get(run.id)
            if now is not None and not now.is_terminal:  # fetched again meanwhile
                raise HTTPException(409, "the run is active again")
        await asyncio.to_thread(shutil.rmtree, request.app.state.runner.run_dir(run.id), ignore_errors=True)
        request.app.state.db.delete(run.id)
        request.app.state.broker.publish({"type": "deleted", "id": run.id, "owner": run.owner_id})

    def result_file(request: Request, run: Run, name: str) -> Path:
        path = request.app.state.runner.run_dir(run.id) / "results" / name
        if not path.exists():
            raise HTTPException(404, f"{name} not available (state {run.state})")
        return path

    @app.get("/api/runs/{run_id}/series")
    def series(request: Request, run: RunDep) -> FileResponse:
        return FileResponse(result_file(request, run, "series.json"), media_type="application/json")

    @app.get("/api/runs/{run_id}/mesh")
    def mesh(request: Request, run: RunDep, view: int | None = None) -> FileResponse:
        name = "mesh.json" if view is None else f"mesh_{int(view)}.json"
        return FileResponse(result_file(request, run, name), media_type="application/json")

    @app.get("/api/runs/{run_id}/views")
    def views(request: Request, run: RunDep) -> list[dict]:
        path = request.app.state.runner.run_dir(run.id) / "results" / "views.json"
        if path.exists():
            return [{"index": i, "name": v["name"]} for i, v in enumerate(json.loads(path.read_text()))]
        return [{"index": None, "name": "3D result"}] if (path.parent / "mesh.json").exists() else []

    @app.get("/api/runs/{run_id}/log")
    async def run_log(request: Request, run: RunDep, lines: int = 80) -> dict:
        return {"text": await request.app.state.runner.tail(run.id, max(1, min(lines, 2000)))}

    # --- studies ------------------------------------------------------------------------

    def _studies(request: Request) -> Studies:
        return request.app.state.studies

    def _study_call(fn, *args, **kwargs):
        """Service errors as HTTP: unknown ids -> 404, bad input -> 422."""
        try:
            return fn(*args, **kwargs)
        except KeyError as e:
            raise HTTPException(404, str(e).strip("'\"")) from e
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        except ValidationError as e:
            raise HTTPException(422, e.errors(include_url=False)) from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.get("/api/studies/{study_id}/members")
    def study_members(study_id: str, request: Request, user: UserDep) -> list[dict]:
        return _study_call(_studies(request).members, user, study_id)

    @app.put("/api/studies/{study_id}/members")
    def set_study_members(study_id: str, body: StudyMembers, request: Request, user: UserDep) -> list[dict]:
        """Share the study (owner only): [{type: user|group, principal, role: viewer|editor}]."""
        audit_note(request, members=[m.model_dump() for m in body.members])
        return _study_call(_studies(request).set_members, user, study_id,
                           [m.model_dump() for m in body.members])


    @app.get("/api/admin/users")
    def admin_users(request: Request, _: AdminDep) -> list[dict]:
        auth = request.app.state.auth
        out = []
        for name in auth.list_users():
            u = auth.get_user(name)
            out.append({"id": u.id, "name": u.display_name or u.id, "email": u.email, "role": u.role,
                        "sso": bool(u.oidc_subject), "password": bool(u.password_hash),
                        "disabled": u.disabled_at is not None, "role_source": u.role_source,
                        "last_login_at": u.last_login_at and u.last_login_at.replace(tzinfo=UTC).isoformat(),
                        "groups": sorted(auth.groups(u.id))})
        return out

    @app.patch("/api/admin/users/{name}")
    def admin_set_role(name: str, body: UserRole, request: Request, admin: AdminDep) -> dict:
        if name == admin and body.role != "admin":
            raise HTTPException(422, "you cannot take away your own administrator role")
        try:
            u = request.app.state.auth.set_role(name, body.role)
        except KeyError as e:
            raise HTTPException(404, "user not found") from e
        audit_note(request, role=body.role)
        logging.getLogger(__name__).info("%s made %s %s", admin, name, body.role)
        return {"id": u.id, "role": u.role}

    @app.post("/api/admin/users/{name}/disable")
    def admin_disable_user(name: str, request: Request, admin: AdminDep) -> dict:
        """Stop the user's sessions, API tokens, terminals and accounts on clusters; their runs go
        on and their data stays."""
        if name == admin:
            raise HTTPException(422, "you cannot disable yourself")
        return _set_disabled(request, admin, name, True)

    @app.post("/api/admin/users/{name}/enable")
    def admin_enable_user(name: str, request: Request, admin: AdminDep) -> dict:
        return _set_disabled(request, admin, name, False)

    def _set_disabled(request: Request, admin: str, name: str, disabled: bool) -> dict:
        try:
            u = request.app.state.auth.set_disabled(name, disabled)
        except KeyError as e:
            raise HTTPException(404, "user not found") from e
        logging.getLogger(__name__).info("%s %s %s", admin, "disabled" if disabled else "enabled", name)
        return {"id": u.id, "disabled": u.disabled_at is not None}

    @app.get("/api/directory")
    def directory(request: Request) -> dict:
        """Users and groups a study can be shared with (names only)."""
        return request.app.state.auth.directory()

    @app.get("/api/studies")
    def list_studies(request: Request, user: UserDep) -> list[dict]:
        svc = _studies(request)
        return [svc.summary(user, st) for st in svc.list(user)]

    @app.post("/api/studies", status_code=201)
    def create_study(body: StudyCreate, request: Request, user: UserDep) -> dict:
        svc = _studies(request)
        st = _study_call(svc.create, user, body.name, body.product, body.objectives,
                         body.baseline_run_id, body.description, body.budget, body.constraints)
        audit_note(request, target_id=st.id, name=body.name, product=body.product)
        return svc.summary(user, st, detail=True)

    @app.get("/api/studies/{study_id}")
    def read_study(study_id: str, request: Request, user: UserDep) -> dict:
        svc = _studies(request)
        return svc.summary(user, _study_call(svc.get, user, study_id), detail=True)

    @app.patch("/api/studies/{study_id}")
    def patch_study(study_id: str, body: StudyPatch, request: Request, user: UserDep) -> dict:
        svc = _studies(request)
        audit_note(request, changes=body.model_dump(exclude_unset=True))
        st = _study_call(svc.update, user, study_id, **body.model_dump(exclude_unset=True))
        return svc.summary(user, st, detail=True)

    @app.delete("/api/studies/{study_id}", status_code=204)
    def delete_study(study_id: str, request: Request, user: UserDep) -> None:
        """Removes the study and its trials; the runs and chats stay."""
        _study_call(_studies(request).delete, user, study_id)

    @app.post("/api/studies/{study_id}/trials/preview")
    def preview_trial(study_id: str, body: TrialCreate, request: Request, user: UserDep) -> dict:
        """The designs a trial would submit and their estimated cost against the study's budget,
        without submitting anything."""
        svc = _studies(request)
        plan = _study_call(svc.plan, user, study_id, body.kind,
                           {**body.spec, "include_baseline": body.include_baseline},
                           body.parent_trial_id, body.options)
        if body.cluster in request.app.state.config.clusters:
            plan["estimate"] = svc.check_budget(
                user, svc.get(user, study_id), body.cluster, body.ntasks,
                len(plan["designs"]) + body.include_baseline, raise_error=False)
        return plan

    @app.post("/api/studies/{study_id}/trials", status_code=201)
    async def create_trial(study_id: str, body: TrialCreate, request: Request, user: UserDep) -> dict:
        trial, runs = _study_call(
            _studies(request).submit, user, study_id, body.kind, body.spec, body.cluster,
            body.ntasks, body.options, body.include_baseline, body.parent_trial_id, body.label,
            body.note, array=body.array, plan_id=body.plan_id)
        audit_note(request, study_id=study_id, target_id=trial.id, kind=body.kind,
                   cluster=body.cluster, runs=[r.id for r in runs])
        return {"trial": trial.to_dict(), "runs": [_public(r) for r in runs]}

    @app.get("/api/studies/{study_id}/export/autosim")
    def export_autosim(study_id: str, request: Request, user: UserDep, source: str = "csv",
                       dedup: str = "none", seed: int = 0, allow_mixed: bool = False,
                       condition: str | None = None) -> Response:
        """The study's time histories as an AutoSim problem (zip: trajectories.npz, draft.json,
        the shared scoring as metrics, simkivo_meta.json). Stratified split; recorded in the audit."""
        svc = _studies(request)
        st = _study_call(svc.get, user, study_id)
        product, runs, _ = _study_call(autosim.collect, request.app.state.db, [st.id])
        ex = _study_call(autosim.build, product, runs, request.app.state.data_dir, studies=[st.id],
                         source=source, dedup=dedup, seed=seed, allow_mixed=allow_mixed, condition=condition)
        audit_note(request, format="autosim", runs=len(ex.manifest["runs"]), source=source,
                   dedup=dedup, excluded=len(ex.manifest["excluded"]))
        return Response(autosim.zip_bytes(ex), media_type="application/zip", headers={
            "content-disposition": f'attachment; filename="autosim-{st.id}.zip"'})

    @app.get("/api/studies/{study_id}/programs")
    def list_programs(study_id: str, request: Request, user: UserDep) -> list[dict]:
        return [p.to_dict() for p in _study_call(_studies(request).programs.list, user, study_id)]

    @app.post("/api/studies/{study_id}/programs", status_code=201)
    def import_program(study_id: str, body: ProgramImport, request: Request, user: UserDep) -> dict:
        """Store an AutoSim simulator with its training data and check it statically; its code is
        not run until an administrator approves it."""
        if body.include_unassigned:
            require_admin(request, user)
        p = _study_call(_studies(request).programs.import_program, user, study_id, body.name, body.code,
                        source=body.source, studies=body.studies, include_unassigned=body.include_unassigned, condition=body.condition,
                        history=body.history, dedup=body.dedup, seed=body.seed,
                        split_labels=body.split_labels, scalars=body.scalars,
                        product=None if not body.include_unassigned else _studies(request).get(user, study_id).product)
        audit_note(request, target_id=p.id, program_status=p.status, code_sha256=p.code_sha256,
                   data_version=p.data_version)
        return p.to_dict()

    @app.get("/api/studies/{study_id}/programs/{program_id}")
    def read_program(study_id: str, program_id: str, request: Request, user: UserDep) -> dict:
        """The program with its code (to review), static check, scores by group and scope."""
        return _study_call(_studies(request).programs.get, user, study_id, program_id).to_dict(code=True)

    @app.delete("/api/studies/{study_id}/programs/{program_id}", status_code=204)
    def delete_program(study_id: str, program_id: str, request: Request, user: UserDep) -> None:
        _study_call(_studies(request).programs.delete, user, study_id, program_id)

    @app.post("/api/studies/{study_id}/programs/{program_id}/approve", status_code=202)
    def approve_program(study_id: str, program_id: str, body: ProgramApprove, request: Request,
                        user: AdminDep) -> dict:
        """Administrators, after reading the code: fit once in a worker process, then score it on
        the acceptance studies by design group (in the background; poll its status)."""
        p = _study_call(_studies(request).programs.approve, user, study_id, program_id, body.acceptance_studies)
        audit_note(request, target_id=p.id, code_sha256=p.code_sha256, acceptance=body.acceptance_studies)
        return p.to_dict()

    @app.post("/api/studies/{study_id}/programs/{program_id}/enable")
    def enable_program(study_id: str, program_id: str, body: ProgramEnable, request: Request,
                       user: AdminDep) -> dict:
        """Administrators: enable the groups that passed; binds code, state, spec, runtime and scope."""
        p = _study_call(_studies(request).programs.enable, user, study_id, program_id, body.groups,
                        body.subgroups)
        audit_note(request, target_id=p.id, approval_sha256=p.approval_sha256,
                   groups=[g for g, s in p.scope["groups"].items() if s["enabled"]],
                   subgroups=[k for k, s in p.scope["subgroups"].items() if s.get("explicit")])
        return p.to_dict()

    @app.post("/api/studies/{study_id}/programs/{program_id}/disable")
    def disable_program(study_id: str, program_id: str, body: ProgramDisable, request: Request,
                        user: AdminDep) -> dict:
        """Administrators: take groups or subgroups off an enabled program (all of it by default), so
        that another program of the study can serve them."""
        p = _study_call(_studies(request).programs.disable, user, study_id, program_id, body.groups,
                        body.subgroups)
        audit_note(request, target_id=p.id, program_status=p.status, groups=body.groups,
                   subgroups=body.subgroups)
        return p.to_dict()

    @app.post("/api/studies/{study_id}/predict")
    def predict_study(study_id: str, body: SurrogatePredict, request: Request, user: UserDep) -> dict:
        """Designs from the enabled programs of the study, each from the program serving its design
        group (memo 20), next to the GP baseline; designs no program serves get the baseline only."""
        return _study_call(_studies(request).programs.predict_study, user, study_id, body.designs)

    @app.post("/api/studies/{study_id}/programs/{program_id}/predict")
    def predict_program(study_id: str, program_id: str, body: SurrogatePredict, request: Request,
                        user: UserDep) -> dict:
        """Time histories and KPIs of designs from the program, next to the GP / POD+GP baseline;
        designs outside the enabled groups or the training ranges are marked out of scope."""
        return _study_call(_studies(request).programs.predict, user, study_id, program_id, body.designs)

    @app.post("/api/studies/{study_id}/programs/{program_id}/propose")
    def propose_program(study_id: str, program_id: str, body: ProgramPropose, request: Request,
                        user: UserDep) -> dict:
        """Designs worth computing next: the largest warning indicator among random designs, and a
        share drawn at random to check the indicator against (memo 15.7). Nothing is submitted."""
        return _study_call(_studies(request).programs.propose, user, study_id, program_id, body.n, body.pool,
                           body.seed, body.by, body.random_fraction)

    @app.get("/api/studies/{study_id}/surrogates")
    def list_surrogates(study_id: str, request: Request, user: UserDep) -> list[dict]:
        return [sg.to_dict() for sg in _study_call(_studies(request).surrogates.list, user, study_id)]

    @app.post("/api/studies/{study_id}/surrogates", status_code=202)
    def train_surrogate(study_id: str, body: SurrogateCreate, request: Request, user: UserDep) -> dict:
        """Fit a surrogate to the study's completed runs (in the background; poll its status)."""
        sg = _study_call(_studies(request).surrogates.train, user, study_id, body.kind)
        audit_note(request, target_id=sg.id, kind=body.kind, runs=len(sg.training_run_ids),
                   worker=sg.worker)
        return sg.to_dict()

    @app.get("/api/studies/{study_id}/surrogates/{surrogate_id}")
    def read_surrogate(study_id: str, surrogate_id: str, request: Request, user: UserDep) -> dict:
        """The surrogate, its cross-validated accuracy and the designs checked with the solver."""
        return _study_call(_studies(request).surrogates.detail, user, study_id, surrogate_id)

    @app.delete("/api/studies/{study_id}/surrogates/{surrogate_id}", status_code=204)
    def delete_surrogate(study_id: str, surrogate_id: str, request: Request, user: UserDep) -> None:
        _study_call(_studies(request).surrogates.delete, user, study_id, surrogate_id)

    @app.post("/api/studies/{study_id}/surrogates/{surrogate_id}/predict")
    def surrogate_predict(study_id: str, surrogate_id: str, body: SurrogatePredict, request: Request,
                          user: UserDep) -> list[dict]:
        """Predicted KPIs (mean, standard deviation) of designs; extrapolated = do not trust."""
        return _study_call(_studies(request).surrogates.predict, user, study_id, surrogate_id,
                           body.designs)

    @app.post("/api/studies/{study_id}/surrogates/{surrogate_id}/field")
    def surrogate_field(study_id: str, surrogate_id: str, body: FieldDesign, request: Request,
                        user: UserDep) -> dict:
        """A field surrogate's surface Cp for a design not computed yet (viewer mesh), with the
        pressure drag per surface group."""
        return _study_call(_studies(request).surrogates.fields.predict_design, user, study_id,
                           surrogate_id, body.design)

    @app.get("/api/studies/{study_id}/surrogates/{surrogate_id}/field/runs/{run_id}")
    def surrogate_field_run(study_id: str, surrogate_id: str, run_id: str, request: Request,
                            user: UserDep) -> dict:
        """A computed run's Cp, the field surrogate's prediction for it and their difference."""
        return _study_call(_studies(request).surrogates.fields.compare_run, user, study_id,
                           surrogate_id, run_id)

    @app.post("/api/studies/{study_id}/surrogates/{surrogate_id}/screen")
    def surrogate_screen(study_id: str, surrogate_id: str, body: SurrogateScreen, request: Request,
                         user: UserDep) -> dict:
        """Predict n random designs and return the best (predicted Pareto front for two
        objectives), a sample for plots and each parameter's sensitivity."""
        svc = _studies(request)
        return _study_call(svc.surrogates.screen, user, study_id, surrogate_id, body.n, body.seed,
                           body.top, svc.design_check(user, study_id, body.base_run_id))

    @app.patch("/api/studies/{study_id}/trials/{trial_id}")
    def patch_trial(study_id: str, trial_id: str, body: TrialPatch, request: Request,
                    user: UserDep) -> dict:
        return _study_call(_studies(request).update_trial, user, study_id, trial_id,
                           **body.model_dump(exclude_unset=True)).to_dict()

    @app.post("/api/studies/{study_id}/runs")
    def attach_runs(study_id: str, body: StudyRuns, request: Request, user: UserDep) -> dict:
        n = _study_call(_studies(request).attach, user, study_id, body.run_ids, body.trial_id)
        _publish_runs(request, body.run_ids)
        return {"attached": n}

    @app.delete("/api/studies/{study_id}/runs/{run_id}", status_code=204)
    def detach_run(study_id: str, run_id: str, request: Request, user: UserDep) -> None:
        _study_call(_studies(request).detach, user, study_id, run_id)
        _publish_runs(request, [run_id])

    def _publish_runs(request: Request, run_ids: list[str]) -> None:
        for i in run_ids:
            if run := request.app.state.db.get(i):
                request.app.state.broker.publish({"type": "run", "run": _public(run)})

    @app.get("/api/studies/{study_id}/chats")
    def study_chats(study_id: str, request: Request, user: UserDep) -> list[dict]:
        _study_call(_studies(request).get, user, study_id)
        return [{k: v for k, v in c.to_dict().items() if k != "messages"}
                for c in request.app.state.chats.store.list(user, study_id=study_id, with_shared=True)]

    @app.post("/api/studies/{study_id}/chats", status_code=201)
    def create_study_chat(study_id: str, request: Request, user: UserDep,
                          body: ChatCreate | None = None) -> dict:
        _study_call(_studies(request).get, user, study_id)
        return _new_chat(request, user, body, study_id)

    # --- chat ---------------------------------------------------------------------------

    def get_chat(chat_id: str, request: Request, user: UserDep):
        """A chat the user may read: their own, or a shared chat of a study they may read."""
        chat = request.app.state.chats.store.get(chat_id)
        if chat is not None and chat.owner_id != user and chat.shared and chat.study_id:
            try:
                _studies(request).get(user, chat.study_id)
                return chat
            except KeyError:
                pass
        if chat is None or chat.owner_id != user:
            raise HTTPException(404, "chat not found")
        return chat

    ChatDep = Annotated[ChatSession, Depends(get_chat)]

    def own_chat(chat: ChatDep, user: UserDep):
        """Writing (messages, approvals, sharing, delete): the chat's owner only."""
        if chat.owner_id != user:
            raise HTTPException(403, f"this chat belongs to {chat.owner_id}; it is shared read-only")
        return chat

    OwnChatDep = Annotated[ChatSession, Depends(own_chat)]

    def _new_chat(request: Request, user: str, body: ChatCreate | None,
                  study_id: str | None = None) -> dict:
        """A chat is bound to one provider for its lifetime; the LLM mode decides which exist."""
        kind = (body.provider if body else None) or default_kind()
        if kind not in chat_kinds():
            why = "needs SIMKIVO_OPENAI_COMPAT_URL" if kind in allowed_kinds() else \
                f"is not available in SIMKIVO_LLM_MODE={current_mode()}"
            raise HTTPException(422, f"LLM provider '{kind}' {why}")
        model = (body.model if body else None) or default_model(kind)
        if not model:
            raise HTTPException(422, f"name a model of '{kind}' (or set SIMKIVO_OPENAI_COMPAT_MODEL)")
        return request.app.state.chats.store.create(user, model, study_id=study_id,
                                                    provider=kind).to_dict()

    @app.get("/api/chat/config")
    async def chat_config(request: Request) -> dict:
        """The LLM mode and, per allowed provider, its models and prices. Nothing is asked of a
        provider the mode does not allow."""
        providers = []
        for kind in chat_kinds():
            try:
                p = request.app.state.chats.provider_for(kind)
            except Exception as e:  # noqa: BLE001 - e.g. SDK not installed: list it as unavailable
                logging.getLogger(__name__).warning("LLM provider %s unavailable: %s", kind, e)
                providers.append({"name": kind, "online": is_online(kind), "available": False,
                                  "error": "not installed or not configured; see the API log"})
                continue
            models = [p.model] if p.model else []
            if hasattr(p, "list_models"):
                try:
                    models = await asyncio.wait_for(p.list_models(), 10)
                except Exception as e:  # noqa: BLE001 - LLM server down: still report the default
                    logging.getLogger(__name__).warning("listing models failed: %s: %s", type(e).__name__, e)
            if not models:  # no default to fall back to
                providers.append({"name": kind, "online": p.online, "available": False,
                                  "error": "the server lists no models; see the API log"})
                continue
            providers.append({"name": kind, "online": p.online, "available": True,
                              "default_model": p.model or models[0], "models": models,
                              "pricing_usd_per_mtok": {"input": p.pricing.input,
                                                       "output": p.pricing.output}})
        return {"mode": current_mode(), "default_provider": default_kind(), "providers": providers}

    @app.post("/api/chats", status_code=201)
    def create_chat(request: Request, user: UserDep, body: ChatCreate | None = None) -> dict:
        return _new_chat(request, user, body)

    @app.get("/api/chats")
    def list_chats(request: Request, user: UserDep) -> list[dict]:
        return [{k: v for k, v in c.to_dict().items() if k != "messages"}
                for c in request.app.state.chats.store.list(user)]

    @app.get("/api/chats/{chat_id}")
    def read_chat(chat: ChatDep) -> dict:
        return chat.to_dict()

    @app.patch("/api/chats/{chat_id}")
    def share_chat(body: ChatShare, request: Request, chat: OwnChatDep) -> dict:
        """Open a study chat to the study's readers (read-only for them), or close it again."""
        if chat.provider == MCP:
            raise HTTPException(422, "an MCP client's chat cannot be shared")
        if body.shared and not chat.study_id:
            raise HTTPException(422, "only a chat in a study can be shared (with the study's readers)")
        return request.app.state.chats.store.update(chat.id, shared=body.shared).to_dict()

    @app.delete("/api/chats/{chat_id}", status_code=204)
    def delete_chat(request: Request, chat: OwnChatDep) -> None:
        if request.app.state.chats.busy(chat.id):
            raise HTTPException(409, "the assistant is still working")
        audit_note(request, title=chat.title, messages=len(chat.messages), study_id=chat.study_id)
        request.app.state.chats.store.delete(chat.id)
        # other tabs drop it from their lists (readers of a shared study chat too)
        request.app.state.broker.publish({"type": "chat_deleted", "chat_id": chat.id,
                                          "owner": chat.owner_id,
                                          "study_id": chat.study_id if chat.shared else None})

    @app.post("/api/chats/{chat_id}/messages", status_code=202)
    async def post_message(body: ChatMessageIn, request: Request, chat: OwnChatDep) -> dict:
        try:
            request.app.state.chats.send(chat, body.text)
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from e
        return {"accepted": True}

    @app.post("/api/chats/{chat_id}/decision", status_code=202)
    async def decide(body: ChatDecision, request: Request, chat: OwnChatDep) -> dict:
        calls = (chat.pending or {}).get("calls") or [{}]
        audit_note(request, approved=body.approved, tool=calls[0].get("name"),
                   arguments=calls[0].get("arguments"), note=body.note[:300])
        try:
            request.app.state.chats.decide(chat, body.approved, body.note)
        except RuntimeError as e:
            raise HTTPException(409, str(e)) from e
        return {"accepted": True}

    # --- API tokens, audit, LLM usage, MCP ------------------------------------------------

    def _tokens(request: Request) -> Tokens:
        return request.app.state.tokens

    @app.get("/api/tokens")
    def list_tokens(request: Request, user: UserDep) -> list[dict]:
        return [t.to_dict() for t in _tokens(request).list(user)]

    @app.post("/api/tokens", status_code=201)
    def create_token(body: TokenCreate, request: Request, user: UserDep) -> dict:
        """The token's value is in the answer once; only its hash is kept."""
        u = request.app.state.auth.get_user(user)
        try:
            tok, value = _tokens(request).create(user, body.name, body.scopes, body.days,
                                                is_admin=u is not None and u.role == "admin")
        except PermissionError as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        audit_note(request, target_id=tok.id, name=tok.name, scopes=tok.scopes,
                   expires_at=tok.to_dict()["expires_at"])
        return {**tok.to_dict(), "token": value}

    @app.delete("/api/tokens/{token_id}", status_code=204)
    def revoke_token(token_id: str, request: Request, user: UserDep) -> None:
        try:
            _tokens(request).revoke(token_id, user)
        except KeyError as e:
            raise HTTPException(404, "token not found") from e

    @app.get("/api/admin/tokens")
    def admin_tokens(request: Request, _: AdminDep) -> list[dict]:
        return [t.to_dict() for t in _tokens(request).list()]

    @app.delete("/api/admin/tokens/{token_id}", status_code=204)
    def admin_revoke_token(token_id: str, request: Request, _: AdminDep) -> None:
        try:
            _tokens(request).revoke(token_id)
        except KeyError as e:
            raise HTTPException(404, "token not found") from e

    def _when(v: str | None, name: str) -> datetime | None:
        if not v:
            return None
        try:
            d = datetime.fromisoformat(v)
        except ValueError as e:
            raise HTTPException(422, f"{name}: use ISO dates like 2026-12-01") from e
        return d if d.tzinfo else d.replace(tzinfo=UTC)

    @app.get("/api/admin/audit", response_model=None)
    def admin_audit(request: Request, _: AdminDep, actor: str | None = None,
                    action: str | None = None, outcome: str | None = None,
                    since: str | None = None, until: str | None = None, limit: int = 500,
                    format: str = "json") -> list[dict] | Response:
        """The audit trail, newest first. format=csv downloads it."""
        events = request.app.state.audit.list(actor, action, outcome, _when(since, "since"),
                                              _when(until, "until"), limit)
        if format == "csv":
            return PlainTextResponse(to_csv(events), media_type="text/csv", headers={
                "Content-Disposition": 'attachment; filename="simkivo-audit.csv"'})
        return [e.to_dict() for e in events]

    @app.get("/api/admin/llm-usage")
    def admin_llm_usage(request: Request, _: AdminDep, month: str | None = None) -> dict:
        """LLM calls of a month (YYYY-MM, default this one) per user, provider and model."""
        now = datetime.now(UTC)
        try:
            start = datetime.strptime(month, "%Y-%m").replace(tzinfo=UTC) if month else \
                now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        except ValueError as e:
            raise HTTPException(422, "month: YYYY-MM") from e
        end = start.replace(year=start.year + start.month // 12, month=start.month % 12 + 1)
        q = (select(LlmUsage.user_id, LlmUsage.provider, LlmUsage.model, func.count(),
                    func.sum(LlmUsage.input_tokens), func.sum(LlmUsage.output_tokens),
                    func.sum(LlmUsage.cost_usd), func.avg(LlmUsage.latency_ms))
             .where(LlmUsage.ts >= start, LlmUsage.ts < end)
             .group_by(LlmUsage.user_id, LlmUsage.provider, LlmUsage.model))
        with request.app.state.db.session() as s:
            rows = [{"user": u, "provider": p, "model": m, "calls": n, "input_tokens": i or 0,
                     "output_tokens": o or 0, "cost_usd": round(c or 0.0, 4),
                     "avg_latency_ms": round(lat or 0)} for u, p, m, n, i, o, c, lat in s.execute(q)]
        rows.sort(key=lambda r: (-r["cost_usd"], -r["calls"]))
        return {"month": start.strftime("%Y-%m"), "rows": rows,
                "total": {"calls": sum(r["calls"] for r in rows),
                          "input_tokens": sum(r["input_tokens"] for r in rows),
                          "output_tokens": sum(r["output_tokens"] for r in rows),
                          "cost_usd": round(sum(r["cost_usd"] for r in rows), 4)}}

    @app.post("/api/mcp", tags=["mcp"])
    async def mcp_endpoint(request: Request) -> Response:
        """MCP (Streamable HTTP, stateless JSON-RPC). Needs an API token."""
        return await mcp.handle(request)

    @app.get("/api/mcp", tags=["mcp"], include_in_schema=False)
    def mcp_get() -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.delete("/api/mcp", include_in_schema=False)
    def mcp_delete() -> Response:
        return Response(status_code=405, headers={"Allow": "POST"})

    @app.get("/api/events")
    async def events(request: Request, user: UserDep) -> StreamingResponse:
        auth, cookie = request.app.state.auth, request.cookies.get(COOKIE)
        by_token = request.state.token is not None

        def alive() -> bool:
            return auth.active(user) if by_token else auth.verify(cookie) == user
        return StreamingResponse(request.app.state.broker.stream(owner=user, alive=alive),
                                 media_type="text/event-stream",
                                 # no-transform: proxies (Next.js rewrites) must not gzip-buffer the stream
                                 headers={"Cache-Control": "no-cache, no-transform",
                                          "X-Accel-Buffering": "no"})

    for route in app.routes:  # OpenAPI: group by the first path segment
        if isinstance(route, APIRoute) and not route.tags:
            seg = route.path.removeprefix("/api/").split("/")[0]
            route.tags = ["admin" if seg == "admin" else "auth" if seg in ("auth", "directory")
                          else "health" if seg in ("healthz", "readyz", "health") else seg]

    def openapi() -> dict:
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version, description=app.description,
                                 routes=app.routes)
            schema.setdefault("components", {})["securitySchemes"] = {
                "token": {"type": "http", "scheme": "bearer",
                          "description": "API token (skv_...) from the dashboard's API tokens page"}}
            schema["security"] = [{"token": []}]
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi
    return app


async def _purge_audit(audit: Audit) -> None:
    """Drop audit records older than SIMKIVO_AUDIT_RETENTION_DAYS, at start and then daily."""
    while True:
        try:
            if n := await asyncio.to_thread(audit.purge):
                logging.getLogger(__name__).info("audit: %d old records removed", n)
        except Exception:
            logging.getLogger(__name__).exception("audit purge failed")
        await asyncio.sleep(86400)


USAGE = """usage: simkivo-api            start the API server (SIMKIVO_HOST, SIMKIVO_PORT)
       simkivo-api COMMAND    user | token | db | backup | doctor | logs | fields | autosim
       simkivo-api COMMAND --help"""


def run() -> None:
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "user":
        from .cli import user_command

        sys.exit(user_command(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "db":
        from .cli import db_command

        sys.exit(db_command(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in ("token", "backup", "doctor", "logs", "fields", "kpis", "autosim"):
        from . import cli

        sys.exit(getattr(cli, f"{sys.argv[1]}_command")(sys.argv[2:]))
    if len(sys.argv) > 1:  # only a call without arguments starts the server
        wants_help = sys.argv[1] in ("-h", "--help", "help")
        print(("" if wants_help else f"simkivo-api: unknown command {sys.argv[1]!r}\n") + USAGE,
              file=sys.stdout if wants_help else sys.stderr)
        sys.exit(0 if wants_help else 2)
    import uvicorn

    logs.setup_logging(Path(os.environ.get("SIMKIVO_DATA", "var")))
    # proxy_headers: trust X-Forwarded-* from the local dashboard proxy only; the access log is
    # written by the app (logs.py), uvicorn keeps out of the logging configuration
    uvicorn.run(create_app(), host=os.environ.get("SIMKIVO_HOST", "127.0.0.1"),
                port=int(os.environ.get("SIMKIVO_PORT", "8000")),
                proxy_headers=True, forwarded_allow_ips="127.0.0.1", log_config=None,
                access_log=False)
