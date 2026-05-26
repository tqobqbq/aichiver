"""Add frontier worker lease liveness notification queue."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0091_add_frontier_worker_lease_liveness_notifications"
down_revision = "0090_add_frontier_ready_queue_lag_notification_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_worker_lease_liveness_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("notification_key", sa.String(length=96), nullable=False),
        sa.Column("target_key", sa.String(length=96), nullable=False),
        sa.Column("notification_kind", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("min_status", sa.String(length=16), nullable=False),
        sa.Column("alert_status", sa.String(length=16), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_error_kind", sa.String(length=120), nullable=True),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("delivery_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("notification_key", name="uq_frontier_worker_lease_liveness_notifications_key"),
    )
    op.create_index(
        "ix_frontier_worker_lease_liveness_notifications_ready",
        "frontier_worker_lease_liveness_notifications",
        ["status", "next_attempt_at", "id"],
    )
    op.create_index(
        "ix_frontier_worker_lease_liveness_notifications_target",
        "frontier_worker_lease_liveness_notifications",
        ["target_key", "status", "next_attempt_at"],
    )
    op.create_index(
        "ix_frontier_worker_lease_liveness_notifications_status_created",
        "frontier_worker_lease_liveness_notifications",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_frontier_worker_lease_liveness_notifications_status_created",
        table_name="frontier_worker_lease_liveness_notifications",
    )
    op.drop_index(
        "ix_frontier_worker_lease_liveness_notifications_target",
        table_name="frontier_worker_lease_liveness_notifications",
    )
    op.drop_index(
        "ix_frontier_worker_lease_liveness_notifications_ready",
        table_name="frontier_worker_lease_liveness_notifications",
    )
    op.drop_table("frontier_worker_lease_liveness_notifications")
