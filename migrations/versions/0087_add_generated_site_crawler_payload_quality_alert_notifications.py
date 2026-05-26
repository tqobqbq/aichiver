"""Add generated site crawler payload quality alert notification queue."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0087_add_generated_site_crawler_payload_quality_alert_notifications"
down_revision = "0086_add_learning_snapshot_export_artifact_pointer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_payload_quality_alert_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("notification_key", sa.String(length=96), nullable=False),
        sa.Column("target_key", sa.String(length=96), nullable=False),
        sa.Column("target_endpoint_hash_prefix", sa.String(length=16), nullable=True),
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
        sa.UniqueConstraint(
            "notification_key",
            name="uq_generated_site_crawler_payload_quality_alert_notifications_key",
        ),
    )
    op.create_index(
        "ix_generated_site_crawler_payload_quality_alert_notifications_ready",
        "generated_site_crawler_payload_quality_alert_notifications",
        ["status", "next_attempt_at", "id"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_quality_alert_notifications_target",
        "generated_site_crawler_payload_quality_alert_notifications",
        ["target_key", "status", "next_attempt_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_quality_alert_notifications_status_created",
        "generated_site_crawler_payload_quality_alert_notifications",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_payload_quality_alert_notifications_status_created",
        table_name="generated_site_crawler_payload_quality_alert_notifications",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_quality_alert_notifications_target",
        table_name="generated_site_crawler_payload_quality_alert_notifications",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_quality_alert_notifications_ready",
        table_name="generated_site_crawler_payload_quality_alert_notifications",
    )
    op.drop_table("generated_site_crawler_payload_quality_alert_notifications")
