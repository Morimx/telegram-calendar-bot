"""scheduled_notifications.kind: aviso, insistencia, pospuesto o alerta

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-19
"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("scheduled_notifications") as batch:
        batch.add_column(
            sa.Column("kind", sa.String(20), nullable=False, server_default="notice")
        )


def downgrade() -> None:
    with op.batch_alter_table("scheduled_notifications") as batch:
        batch.drop_column("kind")
