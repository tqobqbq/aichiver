"""Add generated site crawler schedule claim index."""

from __future__ import annotations

from alembic import op


revision = "0049_add_site_crawler_schedule_claim_index"
down_revision = "0048_add_generated_site_crawler_payloads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_generated_crawler_automation_requests_kind_auto_req",
        "generated_crawler_automation_requests",
        ["automation_kind", "automation_status", "request_status", "requested_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_crawler_automation_requests_kind_auto_req",
        table_name="generated_crawler_automation_requests",
    )
