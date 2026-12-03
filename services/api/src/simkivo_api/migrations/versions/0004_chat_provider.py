"""chat_sessions.provider: the LLM provider kind a chat is bound to

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("chat_sessions") as b:
        b.add_column(sa.Column("provider", sa.String(20), nullable=False, server_default="ollama"))


def downgrade() -> None:
    with op.batch_alter_table("chat_sessions") as b:
        b.drop_column("provider")
