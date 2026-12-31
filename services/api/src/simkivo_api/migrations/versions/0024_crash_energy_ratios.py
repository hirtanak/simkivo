"""runs: energy_absorption_ratio and residual_energy_ratio of the crash box runs, from what they have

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

RUNS = sa.table("runs", sa.column("id", sa.String), sa.column("product", sa.String),
                sa.column("options", sa.JSON), sa.column("kpis", sa.JSON))


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _ratios(kpis: dict, options: dict | None) -> dict:
    """The ratios the run's values give; a ratio that is not known stays missing."""
    out = {}
    absorbed, initial = kpis.get("absorbed_energy_J"), kpis.get("initial_kinetic_energy_J")
    if _number(absorbed) and _number(initial) and initial > 0:
        out["energy_absorption_ratio"] = round(absorbed / initial, 4)
    v, v0 = kpis.get("final_impactor_velocity_ms"), ((options or {}).get("load") or {}).get("velocity_ms")
    if _number(v) and _number(v0) and v0 > 0:
        out["residual_energy_ratio"] = round((v / v0) ** 2, 4)
    return out


def upgrade() -> None:
    con, t = op.get_bind(), RUNS
    for rid, options, kpis in con.execute(
            sa.select(t.c.id, t.c.options, t.c.kpis).where(t.c.product == "crashbox")).all():
        if kpis and (new := _ratios(kpis, options)):
            con.execute(t.update().where(t.c.id == rid).values(kpis=new | kpis))


def downgrade() -> None:
    pass  # extra KPIs do no harm
