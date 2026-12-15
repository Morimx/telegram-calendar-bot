"""reminder_rules y scheduled_notifications

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-16
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UTC = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "reminder_rules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("offset_seconds", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", UTC, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_reminder_rules"),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["calendar_events.id"],
            name="fk_reminder_rules_event_id_calendar_events",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_reminder_rules_user_id_users",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "event_id", "user_id", "offset_seconds", name="uq_reminder_rules_event_user_offset"
        ),
    )
    op.create_table(
        "scheduled_notifications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("rule_id", sa.Integer(), nullable=True),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("scheduled_utc", UTC, nullable=False),
        sa.Column("due_utc", UTC, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("late", sa.Boolean(), nullable=False),
        sa.Column("sent_utc", UTC, nullable=True),
        sa.Column("acked_utc", UTC, nullable=True),
        sa.Column("tg_message_id", sa.BigInteger(), nullable=True),
        sa.Column("last_error", sa.String(300), nullable=True),
        sa.Column("idem_key", sa.String(100), nullable=False),
        sa.Column("created_at", UTC, nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_scheduled_notifications"),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["calendar_events.id"],
            name="fk_scheduled_notifications_event_id_calendar_events",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_scheduled_notifications_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["reminder_rules.id"],
            name="fk_scheduled_notifications_rule_id_reminder_rules",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["scheduled_notifications.id"],
            name="fk_scheduled_notifications_parent_id_scheduled_notifications",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("idem_key", name="uq_scheduled_notifications_idem_key"),
    )
    op.create_index(
        "ix_scheduled_notifications_status_due",
        "scheduled_notifications",
        ["status", "due_utc"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_scheduled_notifications_status_due", table_name="scheduled_notifications"
    )
    op.drop_table("scheduled_notifications")
    op.drop_table("reminder_rules")
