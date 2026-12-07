"""webhooks: the job-completion notifications' outbound half (M16 slice 5)

Generic webhook delivery of the plan notifications' channel-agnostic
payload slots (Discord/Slack both ingest webhooks natively — one
implementation covers them). `webhook_endpoints` is the owner's config
(https URL, optional HMAC-SHA256 secret, event-kind filter, enable
flag); `webhook_deliveries` is the delivery log with the
(endpoint, notification) unique constraint as the idempotence and
retry-resume key — a failed delivery resumes next tick, a delivered
one never re-sends. Delivered is not read: the in-app read_at stays
the in-app concern.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-06

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("secret", sa.Text(), nullable=True),
        # Space-separated notification kinds; empty = all.
        sa.Column("event_kinds", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "endpoint_id",
            sa.Integer(),
            sa.ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "notification_id",
            sa.Integer(),
            sa.ForeignKey(
                "build_plan_notifications.id", ondelete="SET NULL"
            ),
            nullable=True,
        ),
        # Denormalized — the delivery log outlives the notification.
        sa.Column("plan_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("delivered_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "endpoint_id",
            "notification_id",
            name="uq_webhook_delivery",
        ),
    )
    op.create_index(
        "ix_webhook_deliveries_endpoint",
        "webhook_deliveries",
        ["endpoint_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_webhook_deliveries_endpoint",
        table_name="webhook_deliveries",
    )
    op.drop_table("webhook_deliveries")
    op.drop_table("webhook_endpoints")
