"""Add topic frontier state table."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0024_add_topic_frontier_state_table"
down_revision = "0023_add_topic_frontier_review_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "topic_frontier_states",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("discovery_depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("discovery_source_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("discovery_source_capture_kind", sa.String(length=16), nullable=True),
        sa.Column("discovery_source_capture_id", sa.Integer(), nullable=True),
        sa.Column("crawl_status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("priority_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("topic_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("uncertainty_score", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("score_breakdown_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("suppression_reason", sa.String(length=120), nullable=True),
        sa.Column("retry_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revisit_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_selected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("selected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_render_mode", sa.String(length=32), nullable=True),
        sa.Column("last_content_signature", sa.String(length=64), nullable=True),
        sa.Column("duplicate_cluster_key", sa.String(length=255), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("url_id", name="uq_topic_frontier_states_url"),
    )
    op.create_index(
        "ix_topic_frontier_states_status_priority",
        "topic_frontier_states",
        ["crawl_status", "priority_score"],
    )
    op.create_index("ix_topic_frontier_states_retry_after", "topic_frontier_states", ["retry_after"])
    op.create_index("ix_topic_frontier_states_revisit_after", "topic_frontier_states", ["revisit_after"])
    op.create_index("ix_topic_frontier_states_topic_score", "topic_frontier_states", ["topic_score"])


def downgrade() -> None:
    op.drop_index("ix_topic_frontier_states_topic_score", table_name="topic_frontier_states")
    op.drop_index("ix_topic_frontier_states_revisit_after", table_name="topic_frontier_states")
    op.drop_index("ix_topic_frontier_states_retry_after", table_name="topic_frontier_states")
    op.drop_index("ix_topic_frontier_states_status_priority", table_name="topic_frontier_states")
    op.drop_table("topic_frontier_states")
