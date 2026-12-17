"""trajectory_programs: imported AutoSim simulators (v0.7.0)

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trajectory_programs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("study_id", sa.String(32), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("source", sa.String(200), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("code_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("static_check", sa.JSON(), nullable=False),
        sa.Column("input_spec", sa.JSON(), nullable=False),
        sa.Column("data_version", sa.String(64), nullable=False),
        sa.Column("runtime", sa.JSON(), nullable=False),
        sa.Column("state_sha256", sa.String(64), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("validation", sa.JSON(), nullable=False),
        sa.Column("acceptance_studies", sa.JSON(), nullable=False),
        sa.Column("scope", sa.JSON(), nullable=False),
        sa.Column("approval_sha256", sa.String(64), nullable=False),
        sa.Column("fit_approved_by", sa.String(64), nullable=True),
        sa.Column("enabled_by", sa.String(64), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_trajectory_programs_study_id", "trajectory_programs", ["study_id"])


def downgrade() -> None:
    op.drop_index("ix_trajectory_programs_study_id", "trajectory_programs")
    op.drop_table("trajectory_programs")
