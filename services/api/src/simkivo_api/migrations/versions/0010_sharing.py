"""study_members (sharing a study with users or groups) and user_groups

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "study_members",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("study_id", sa.String(32), nullable=False),
        sa.Column("principal_type", sa.String(10), nullable=False),
        sa.Column("principal", sa.String(200), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_study_members_study_id", "study_members", ["study_id"])
    op.create_table(
        "user_groups",
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("group", sa.String(200), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("user_groups")
    op.drop_index("ix_study_members_study_id", "study_members")
    op.drop_table("study_members")
