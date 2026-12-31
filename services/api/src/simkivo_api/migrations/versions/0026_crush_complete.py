"""runs: crush_complete of the crash box runs, where the stored final speed tells

Runs are compared only with crush_complete = 1. The speed was stored with three digits: 0 may be an impactor
that still moves, so such a run gets no value and is not compared until `simkivo-api kpis backfill` has read its
time history. That also checks the histories of the others, which this migration cannot.

Revision ID: 0026
Revises: 0025
"""

import math

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

RUNS = sa.table("runs", sa.column("id", sa.String), sa.column("product", sa.String), sa.column("kpis", sa.JSON))


def upgrade() -> None:
    con, t = op.get_bind(), RUNS
    for rid, kpis in con.execute(sa.select(t.c.id, t.c.kpis).where(t.c.product == "crashbox")).all():
        v = (kpis or {}).get("final_impactor_velocity_ms")
        if "crush_complete" in (kpis or {}) or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if math.isfinite(v) and v != 0:
            con.execute(t.update().where(t.c.id == rid).values(kpis=kpis | {"crush_complete": int(v < 0)}))


def downgrade() -> None:
    pass  # an extra KPI does no harm
