"""Add generated crawler automation request claim lease metadata."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0042_add_generated_crawler_automation_request_claim_lease"
down_revision = "0041_add_generated_crawler_automation_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("claimed_by_worker", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("claim_token_hash_prefix", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("claim_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "generated_crawler_automation_requests",
        sa.Column("claim_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_index(
        "ix_generated_crawler_automation_requests_status_claim_expires",
        "generated_crawler_automation_requests",
        ["request_status", "claim_expires_at"],
    )
    op.create_index(
        "ix_generated_crawler_automation_requests_worker_status_expires",
        "generated_crawler_automation_requests",
        ["claimed_by_worker", "request_status", "claim_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_crawler_automation_requests_worker_status_expires",
        table_name="generated_crawler_automation_requests",
    )
    op.drop_index(
        "ix_generated_crawler_automation_requests_status_claim_expires",
        table_name="generated_crawler_automation_requests",
    )
    op.drop_column("generated_crawler_automation_requests", "claim_json")
    op.drop_column("generated_crawler_automation_requests", "claim_count")
    op.drop_column("generated_crawler_automation_requests", "claim_token_hash_prefix")
    op.drop_column("generated_crawler_automation_requests", "claim_token_hash")
    op.drop_column("generated_crawler_automation_requests", "claim_expires_at")
    op.drop_column("generated_crawler_automation_requests", "claimed_at")
    op.drop_column("generated_crawler_automation_requests", "claimed_by_worker")
