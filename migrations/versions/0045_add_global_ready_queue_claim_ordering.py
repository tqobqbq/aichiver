"""Add global topic-aware claim ordering index to frontier_ready_queue."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0045_add_global_ready_queue_claim_ordering"
down_revision = "0044_add_frontier_ready_queue_topic_claim_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_frontier_ready_queue_global_topic_claim_ordering",
        "frontier_ready_queue",
        [
            sa.text("ready_bucket"),
            sa.text("topic_score_bucket DESC"),
            sa.text("branch_yield_score DESC"),
            sa.text("ready_at"),
            sa.text("priority_desc"),
            sa.text("shard_id"),
            sa.text("url_id"),
        ],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_frontier_ready_queue_global_topic_claim_ordering",
        table_name="frontier_ready_queue",
    )
