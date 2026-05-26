"""Add generated site crawler schedule cursor processed marker."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0050_add_site_crawler_schedule_cursor_processed"
down_revision = "0049_add_site_crawler_schedule_claim_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("schedule_cursor_processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_generated_crawler_automation_requests_site_schedule_cursor",
        "generated_crawler_automation_requests",
        [
            "automation_kind",
            "automation_status",
            "request_status",
            "schedule_cursor_processed_at",
            "completed_at",
        ],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_crawler_automation_requests_site_schedule_cursor",
        table_name="generated_crawler_automation_requests",
    )
    op.drop_column("generated_crawler_automation_requests", "schedule_cursor_processed_at")
