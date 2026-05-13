"""Add pending network responses.

Revision ID: 0022_add_pending_network_responses
Revises: 0021_add_crawl_proxies
Create Date: 2026-05-12
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0022_add_pending_network_responses"
down_revision = "0021_add_crawl_proxies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_network_responses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("method_code", sa.Integer(), sa.ForeignKey("request_method_codes.id"), nullable=False),
        sa.Column("source_capture_kind", sa.String(length=16), nullable=False),
        sa.Column("source_capture_id", sa.Integer(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("content_type", sa.String(length=255), nullable=True),
        sa.Column("headers_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("body_bytes", sa.LargeBinary(), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_pending_network_responses_url_id", "pending_network_responses", ["url_id"])
    op.create_index("ix_pending_network_responses_method_code", "pending_network_responses", ["method_code"])
    op.create_index("ix_pending_network_responses_url_used", "pending_network_responses", ["url_id", "used_at"])
    op.create_index("ix_pending_network_responses_created", "pending_network_responses", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_pending_network_responses_created", table_name="pending_network_responses")
    op.drop_index("ix_pending_network_responses_url_used", table_name="pending_network_responses")
    op.drop_index("ix_pending_network_responses_method_code", table_name="pending_network_responses")
    op.drop_index("ix_pending_network_responses_url_id", table_name="pending_network_responses")
    op.drop_table("pending_network_responses")
