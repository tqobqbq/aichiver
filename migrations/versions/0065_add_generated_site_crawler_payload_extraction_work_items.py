"""Add generated site crawler payload extraction work items."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0065_add_generated_site_crawler_payload_extraction_work_items"
down_revision = "0064_add_search_index_worker_fleet_target_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_payload_extraction_work_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("queue_key", sa.String(length=160), nullable=False),
        sa.Column("site_crawler_id", sa.Integer(), sa.ForeignKey("generated_site_crawlers.id"), nullable=False),
        sa.Column("generated_run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=False),
        sa.Column("attempt_id", sa.Integer(), sa.ForeignKey("frontier_attempts.id"), nullable=True),
        sa.Column("crawl_job_id", sa.Integer(), sa.ForeignKey("crawl_jobs.id"), nullable=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("source_capture_kind", sa.String(length=16), nullable=False),
        sa.Column("source_capture_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("claimed_by", sa.String(length=255), nullable=True),
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_result_status", sa.String(length=32), nullable=True),
        sa.Column("last_error_kind", sa.String(length=120), nullable=True),
        sa.Column("work_item_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("queue_key", name="uq_generated_site_crawler_payload_extraction_work_items_key"),
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_work_items_ready",
        "generated_site_crawler_payload_extraction_work_items",
        ["status", "next_attempt_at", "id"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_work_items_crawler",
        "generated_site_crawler_payload_extraction_work_items",
        ["site_crawler_id", "status", "next_attempt_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_work_items_capture",
        "generated_site_crawler_payload_extraction_work_items",
        ["source_capture_kind", "source_capture_id", "status"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_work_items_claim",
        "generated_site_crawler_payload_extraction_work_items",
        ["claim_token_hash", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_work_items_claim",
        table_name="generated_site_crawler_payload_extraction_work_items",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_work_items_capture",
        table_name="generated_site_crawler_payload_extraction_work_items",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_work_items_crawler",
        table_name="generated_site_crawler_payload_extraction_work_items",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_work_items_ready",
        table_name="generated_site_crawler_payload_extraction_work_items",
    )
    op.drop_table("generated_site_crawler_payload_extraction_work_items")
