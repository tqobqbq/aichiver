"""Add generated crawler automation request completion metadata."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0043_add_generated_crawler_automation_request_completion"
down_revision = "0042_add_generated_crawler_automation_request_claim_lease"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("completion_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("completion_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_index(
        "ix_generated_crawler_automation_requests_status_completed",
        "generated_crawler_automation_requests",
        ["request_status", "completed_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_crawler_automation_requests_status_completed",
        table_name="generated_crawler_automation_requests",
    )
    op.drop_column("generated_crawler_automation_requests", "completion_json")
    op.drop_column("generated_crawler_automation_requests", "completion_status")
    op.drop_column("generated_crawler_automation_requests", "completed_at")
