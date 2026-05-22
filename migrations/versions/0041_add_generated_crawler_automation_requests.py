"""Add generated crawler automation requests."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0041_add_generated_crawler_automation_requests"
down_revision = "0040_add_pending_response_external_body_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_crawler_automation_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_key", sa.String(length=255), nullable=False),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=False),
        sa.Column("latest_run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=True),
        sa.Column("automation_kind", sa.String(length=32), nullable=False),
        sa.Column("automation_status", sa.String(length=64), nullable=False),
        sa.Column("deployment_status", sa.String(length=64), nullable=False),
        sa.Column("trigger", sa.String(length=120), nullable=False),
        sa.Column("request_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("requested_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("request_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.UniqueConstraint("run_key", name="uq_generated_crawler_automation_requests_run_key"),
    )
    op.create_index(
        "ix_generated_crawler_automation_requests_script_id",
        "generated_crawler_automation_requests",
        ["script_id"],
    )
    op.create_index(
        "ix_generated_crawler_automation_requests_kind_status",
        "generated_crawler_automation_requests",
        ["automation_kind", "request_status", "requested_at"],
    )
    op.create_index(
        "ix_generated_crawler_automation_requests_status_requested",
        "generated_crawler_automation_requests",
        ["request_status", "requested_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_crawler_automation_requests_status_requested",
        table_name="generated_crawler_automation_requests",
    )
    op.drop_index(
        "ix_generated_crawler_automation_requests_kind_status",
        table_name="generated_crawler_automation_requests",
    )
    op.drop_index(
        "ix_generated_crawler_automation_requests_script_id",
        table_name="generated_crawler_automation_requests",
    )
    op.drop_table("generated_crawler_automation_requests")
