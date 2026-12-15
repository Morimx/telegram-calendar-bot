"""sync_state

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-16
"""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

UTC = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "sync_state",
        sa.Column("calendar_id", sa.String(255), nullable=False),
        sa.Column("sync_token", sa.Text(), nullable=True),
        sa.Column("last_ok_utc", UTC, nullable=True),
        sa.Column("last_expand_utc", UTC, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column("fail_count", sa.Integer(), nullable=False),
        sa.Column("alerted", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("calendar_id", name="pk_sync_state"),
    )


def downgrade() -> None:
    op.drop_table("sync_state")
