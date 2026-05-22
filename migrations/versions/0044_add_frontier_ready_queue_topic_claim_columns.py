"""Add topic-aware claim ordering columns to frontier_ready_queue."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0044_add_frontier_ready_queue_topic_claim_columns"
down_revision = "0043_add_generated_crawler_automation_request_completion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "frontier_ready_queue",
        sa.Column(
            "topic_score_bucket",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "frontier_ready_queue",
        sa.Column(
            "branch_yield_score",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.create_index(
        "ix_frontier_ready_queue_topic_claim_ordering",
        "frontier_ready_queue",
        [
            sa.text("shard_id"),
            sa.text("ready_bucket"),
            sa.text("topic_score_bucket DESC"),
            sa.text("branch_yield_score DESC"),
            sa.text("ready_at"),
            sa.text("priority_desc"),
            sa.text("url_id"),
        ],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_frontier_ready_queue_topic_claim_ordering",
        table_name="frontier_ready_queue",
    )
    op.drop_column("frontier_ready_queue", "branch_yield_score")
    op.drop_column("frontier_ready_queue", "topic_score_bucket")
