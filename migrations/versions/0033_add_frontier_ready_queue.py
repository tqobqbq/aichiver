"""Add durable frontier ready queue rows."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0033_add_frontier_ready_queue"
down_revision = "0032_add_topic_frontier_next_eligible_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_ready_queue",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column(
            "topic_frontier_state_id",
            sa.Integer(),
            sa.ForeignKey("topic_frontier_states.id"),
            nullable=True,
        ),
        sa.Column("apex_domain_id", sa.Integer(), sa.ForeignKey("apex_domains.id"), nullable=False),
        sa.Column("full_domain_id", sa.Integer(), sa.ForeignKey("full_domains.id"), nullable=False),
        sa.Column("shard_id", sa.Integer(), nullable=False),
        sa.Column("ready_bucket", sa.Integer(), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("priority_desc", sa.Integer(), nullable=False),
        sa.Column("priority_score", sa.Integer(), nullable=False),
        sa.Column("crawl_status", sa.String(length=32), nullable=False),
        sa.Column("eligible_by_domain", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("suppression_hint", sa.String(length=120), nullable=True),
        sa.Column("should_render", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("canonical_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("host_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("row_key_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("url_id", name="uq_frontier_ready_queue_url"),
    )
    op.create_index(
        "ix_frontier_ready_queue_ready_claim",
        "frontier_ready_queue",
        ["shard_id", "ready_bucket", "ready_at", "priority_desc", "url_id"],
    )
    op.create_index(
        "ix_frontier_ready_queue_state",
        "frontier_ready_queue",
        ["crawl_status", "ready_at"],
    )
    op.create_index(
        "ix_frontier_ready_queue_apex",
        "frontier_ready_queue",
        ["apex_domain_id", "ready_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_frontier_ready_queue_apex", table_name="frontier_ready_queue")
    op.drop_index("ix_frontier_ready_queue_state", table_name="frontier_ready_queue")
    op.drop_index("ix_frontier_ready_queue_ready_claim", table_name="frontier_ready_queue")
    op.drop_table("frontier_ready_queue")
