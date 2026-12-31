"""surrogates: what the training runs shared (options, parameters that are not inputs)

NULL (surrogates from before) = to be read from the training runs, while they all exist.

Revision ID: 0025
Revises: 0024
"""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("surrogates") as b:
        b.add_column(sa.Column("trained_on", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("surrogates") as b:
        b.drop_column("trained_on")
