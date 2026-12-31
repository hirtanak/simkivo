"""studies: keep the objectives a study was made with

Studies without objectives of their own followed the product's current defaults. They now store
them, so that a new default does not change their best design, front and next trials. Existing
studies get the defaults from before the crash box's changed; objectives a user chose stay.

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

# the products' default objectives up to this revision (frozen: do not follow products.py)
DEFAULTS = {
    "crashbox": ["absorbed_energy_J", "peak_force_kN"],
    "ahmed": ["Cd", "Cl"],
    "motorbike_screen": ["Cd", "Cd_helmet"],
    "motorbike_les": ["Cd_mean", "Cd_rms"],
    "motorbike_splash": ["peak_down_N_total", "impulse_Ns_total"],
    "bench_beam": ["tip_deflection_m"],
    "beam_section": ["mass_kg", "tip_deflection_m"],
    "truss_sizing": ["weight_lb", "max_displacement_in"],
    "airfoil_flow": ["drag_counts"],
    "airfoil_shape_opt": ["drag_ratio"],
    "bench_channel": ["pressure_drop_pa"],
    "bench_cylinder": ["Cd"],
}


def upgrade() -> None:
    with op.batch_alter_table("studies") as b:
        b.add_column(sa.Column("objectives_default", sa.Boolean(), nullable=False,
                               server_default=sa.false()))
    t = sa.table("studies", sa.column("id", sa.String), sa.column("product", sa.String),
                 sa.column("objectives", sa.JSON), sa.column("objectives_default", sa.Boolean))
    con = op.get_bind()
    for sid, product, objectives in con.execute(sa.select(t.c.id, t.c.product, t.c.objectives)).all():
        if not objectives and product in DEFAULTS:
            con.execute(t.update().where(t.c.id == sid).values(objectives=DEFAULTS[product],
                                                               objectives_default=True))


def downgrade() -> None:
    with op.batch_alter_table("studies") as b:
        b.drop_column("objectives_default")
