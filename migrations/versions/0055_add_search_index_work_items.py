"""Add search index work item queue."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0055_add_search_index_work_items"
down_revision = "0054_add_preservation_event_log"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "search_index_work_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("queue_key", sa.String(length=96), nullable=False),
        sa.Column("capture_kind", sa.String(length=16), nullable=False),
        sa.Column("capture_id", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("claimed_by", sa.String(length=255), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_result_status", sa.String(length=32), nullable=True),
        sa.Column("last_error_kind", sa.String(length=120), nullable=True),
        sa.Column("work_item_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("queue_key", name="uq_search_index_work_items_queue_key"),
    )
    op.create_index(
        "ix_search_index_work_items_ready",
        "search_index_work_items",
        ["status", "next_attempt_at", "id"],
    )
    op.create_index(
        "ix_search_index_work_items_capture",
        "search_index_work_items",
        ["capture_kind", "capture_id", "status"],
    )
    op.create_index(
        "ix_search_index_work_items_claim",
        "search_index_work_items",
        ["claimed_by", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_search_index_work_items_claim", table_name="search_index_work_items")
    op.drop_index("ix_search_index_work_items_capture", table_name="search_index_work_items")
    op.drop_index("ix_search_index_work_items_ready", table_name="search_index_work_items")
    op.drop_table("search_index_work_items")
