"""runs: energy_absorption_ratio of the crash box runs, from the energies they already have

Revision ID: 0024
Revises: 0023
"""

import math

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

KEY = "energy_absorption_ratio"
RUNS = sa.table("runs", sa.column("id", sa.String), sa.column("product", sa.String), sa.column("kpis", sa.JSON))


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def upgrade() -> None:
    con, t = op.get_bind(), RUNS
    for rid, kpis in con.execute(sa.select(t.c.id, t.c.kpis).where(t.c.product == "crashbox")).all():
        if not kpis or KEY in kpis:
            continue
        absorbed, initial = kpis.get("absorbed_energy_J"), kpis.get("initial_kinetic_energy_J")
        if _number(absorbed) and _number(initial) and initial > 0:  # else unknown: stays missing
            con.execute(t.update().where(t.c.id == rid).values(kpis={**kpis, KEY: round(absorbed / initial, 4)}))


def downgrade() -> None:
    pass  # an extra KPI does no harm
