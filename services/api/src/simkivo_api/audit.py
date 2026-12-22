"""Audit trail: who did what, in the database (Audit page, CSV) and in audit.jsonl.

Every state-changing API request is recorded by the app's middleware under a name derived from
its route (`ACTIONS`); endpoints add details with `note(request, ...)`. Sign-ins, chat tools that
ran after an approval, MCP tool calls and CLI commands are recorded where they happen.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select

from . import logs
from .db import AuditEvent, Database

log = logging.getLogger("simkivo.audit")

# (method, route template) -> action; the target is the route's first path parameter
ACTIONS: dict[tuple[str, str], str] = {
    ("POST", "/api/auth/logout"): "auth.logout",
    ("POST", "/api/runs"): "run.create",
    ("POST", "/api/runs/{run_id}/cancel"): "run.cancel",
    ("POST", "/api/runs/{run_id}/restart"): "run.restart",
    ("POST", "/api/runs/{run_id}/refetch"): "run.refetch",
    ("DELETE", "/api/runs/{run_id}"): "run.delete",
    ("POST", "/api/studies"): "study.create",
    ("PATCH", "/api/studies/{study_id}"): "study.update",
    ("DELETE", "/api/studies/{study_id}"): "study.delete",
    ("PUT", "/api/studies/{study_id}/members"): "study.share",
    ("POST", "/api/studies/{study_id}/trials"): "trial.create",
    ("PATCH", "/api/studies/{study_id}/trials/{trial_id}"): "trial.update",
    ("POST", "/api/studies/{study_id}/runs"): "study.attach_runs",
    ("DELETE", "/api/studies/{study_id}/runs/{run_id}"): "study.detach_run",
    ("POST", "/api/studies/{study_id}/chats"): "chat.create",
    ("POST", "/api/studies/{study_id}/surrogates"): "surrogate.train",
    ("DELETE", "/api/studies/{study_id}/surrogates/{surrogate_id}"): "surrogate.delete",
    ("POST", "/api/studies/{study_id}/programs"): "program.import",
    ("POST", "/api/studies/{study_id}/programs/{program_id}/approve"): "program.approve",
    ("POST", "/api/studies/{study_id}/programs/{program_id}/enable"): "program.enable",
    ("POST", "/api/studies/{study_id}/programs/{program_id}/disable"): "program.disable",
    ("DELETE", "/api/studies/{study_id}/programs/{program_id}"): "program.delete",
    ("POST", "/api/chats"): "chat.create",
    ("PATCH", "/api/chats/{chat_id}"): "chat.share",
    ("DELETE", "/api/chats/{chat_id}"): "chat.delete",
    ("POST", "/api/chats/{chat_id}/decision"): "chat.decision",
    ("POST", "/api/clusters"): "cluster.add",
    ("PUT", "/api/clusters/{name}"): "cluster.update",
    ("DELETE", "/api/clusters/{name}"): "cluster.remove",
    ("PUT", "/api/clusters/{name}/access"): "cluster.access",
    ("POST", "/api/clusters/{name}/deploy-solvers"): "cluster.deploy_solvers",
    ("POST", "/api/clusters/{name}/test-job"): "cluster.test_job",
    ("POST", "/api/cluster-connect/trust"): "cluster.trust_host",
    ("POST", "/api/clusters/{name}/{action}"): "cluster.power",
    ("POST", "/api/cloud/servers"): "cloud.server_create",
    ("POST", "/api/cloud/servers/{name}/start"): "cloud.server_start",
    ("POST", "/api/cloud/servers/{name}/stop"): "cloud.server_stop",
    ("POST", "/api/cloud/servers/{name}/node-image"): "cloud.node_image",
    ("DELETE", "/api/cloud/servers/{name}"): "cloud.server_delete",
    ("POST", "/api/cloud/servers/{name}/clusters"): "cloud.cluster_create",
    ("DELETE", "/api/cloud/clusters/{name}"): "cloud.cluster_delete",
    ("POST", "/api/terminal/tickets"): "terminal.open",
    ("PUT", "/api/terminal/accounts/{cluster}"): "terminal.account_register",
    ("POST", "/api/terminal/accounts/{cluster}/test"): "terminal.account_test",
    ("DELETE", "/api/terminal/accounts/{cluster}"): "terminal.account_remove",
    ("PUT", "/api/clusters/{name}/terminal-accounts"): "cluster.terminal_accounts",
    ("PATCH", "/api/admin/users/{name}"): "user.role",
    ("POST", "/api/admin/users/{name}/disable"): "user.disable",
    ("POST", "/api/admin/users/{name}/enable"): "user.enable",
    ("POST", "/api/tokens"): "token.create",
    # reads recorded all the same: a whole study's data leaves the server
    ("GET", "/api/studies/{study_id}/export/autosim"): "study.export",
    ("DELETE", "/api/tokens/{token_id}"): "token.revoke",
}
# state-changing in form only (previews, plans, checks) or recorded elsewhere
SKIP = {("POST", "/api/auth/login"), ("POST", "/api/chats/{chat_id}/messages"),
        ("POST", "/api/cloud/preflight"), ("POST", "/api/cloud/plan"),
        ("POST", "/api/studies/{study_id}/trials/preview"), ("POST", "/api/mcp"),
        ("POST", "/api/studies/{study_id}/surrogates/{surrogate_id}/predict"),
        ("POST", "/api/studies/{study_id}/surrogates/{surrogate_id}/screen"),
        ("POST", "/api/studies/{study_id}/surrogates/{surrogate_id}/field"),
        ("POST", "/api/studies/{study_id}/programs/{program_id}/predict"),
        ("POST", "/api/studies/{study_id}/predict"),
        ("POST", "/api/studies/{study_id}/programs/{program_id}/propose")}


def action_for(method: str, route: str) -> str | None:
    """The action a request is recorded under; None for reads (except exports) and SKIP."""
    if (method, route) in ACTIONS:
        return ACTIONS[(method, route)]
    if method in ("GET", "HEAD", "OPTIONS") or (method, route) in SKIP:
        return None
    return ACTIONS.get((method, route)) or f"{method.lower()} {route.removeprefix('/api')}"


def outcome_of(status: int) -> str:
    return "ok" if status < 400 else "denied" if status in (401, 403, 429) else "failed"


def note(request: Any, **detail: Any) -> None:
    """Endpoints: add details (target_id=... sets the target) to this request's audit record."""
    request.state.audit = {**getattr(request.state, "audit", {}), **detail}


class Audit:
    def __init__(self, db: Database) -> None:
        self.db = db

    def record(self, action: str, *, actor: str | None = None, via: str | None = None,
               target_type: str | None = None, target_id: str | None = None, outcome: str = "ok",
               status: int | None = None, client: str | None = None, **detail: Any) -> None:
        ctx = logs.context()
        ev = AuditEvent(ts=datetime.now(UTC), actor=actor or ctx.get("actor"),
                        via=via or ctx.get("via") or "web", action=action[:60],
                        target_type=target_type, target_id=(str(target_id)[:200] if target_id else None),
                        outcome=outcome, status=status, detail=logs.redact(detail),
                        client=client or ctx.get("client"), request_id=ctx.get("request_id"))
        try:
            with self.db.session() as s:
                s.add(ev)
                s.commit()
        except Exception:
            logging.getLogger(__name__).exception("audit record not stored: %s", action)
        log.info("%s %s%s", action, outcome, f" {target_type}:{target_id}" if target_id else "",
                 # top-level fields (they replace the request context's actor and via), so log
                 # stores such as VictoriaLogs can search them directly
                 extra={"event": action, "actor": ev.actor, "via": ev.via, "target_type": target_type,
                        "target_id": ev.target_id, "outcome": outcome, "status": status,
                        "detail": ev.detail})

    def list(self, actor: str | None = None, action: str | None = None, outcome: str | None = None,
             since: datetime | None = None, until: datetime | None = None,
             limit: int = 500) -> list[AuditEvent]:
        with self.db.session() as s:
            q = select(AuditEvent)
            if actor:
                q = q.where(AuditEvent.actor == actor)
            if action:  # "run" matches run.create, run.cancel, ...
                q = q.where(AuditEvent.action.startswith(action))
            if outcome:
                q = q.where(AuditEvent.outcome == outcome)
            if since:
                q = q.where(AuditEvent.ts >= since)
            if until:
                q = q.where(AuditEvent.ts < until)
            return list(s.scalars(q.order_by(AuditEvent.ts.desc(), AuditEvent.id.desc())
                                  .limit(max(1, min(limit, 10000)))))

    def purge(self, days: int | None = None) -> int:
        cutoff = datetime.now(UTC) - timedelta(days=days or logs.audit_retention_days())
        with self.db.session() as s:
            n = s.execute(delete(AuditEvent).where(AuditEvent.ts < cutoff)).rowcount
            s.commit()
        return n or 0


CSV_COLUMNS = ["ts", "actor", "via", "action", "target_type", "target_id", "outcome", "status",
               "client", "request_id", "detail"]


def to_csv(events: list[AuditEvent]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for e in events:
        d = e.to_dict()
        d["detail"] = json.dumps(d["detail"], ensure_ascii=False) if d["detail"] else ""
        w.writerow([d[c] for c in CSV_COLUMNS])
    return buf.getvalue()
