"""users: email, display name, role, OIDC subject

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("email", sa.String(320), nullable=True))
        b.add_column(sa.Column("display_name", sa.String(200), nullable=True))
        b.add_column(sa.Column("role", sa.String(20), nullable=False, server_default="member"))
        b.add_column(sa.Column("oidc_subject", sa.String(500), nullable=True))
        b.create_index("ix_users_email", ["email"])
        b.create_unique_constraint("uq_users_oidc_subject", ["oidc_subject"])


def downgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.drop_constraint("uq_users_oidc_subject", type_="unique")
        b.drop_index("ix_users_email")
        for c in ("oidc_subject", "role", "display_name", "email"):
            b.drop_column(c)
