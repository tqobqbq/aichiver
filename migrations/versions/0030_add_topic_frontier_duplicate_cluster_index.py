"""Add topic frontier duplicate cluster index."""

from __future__ import annotations

from alembic import op


revision = "0030_add_topic_frontier_duplicate_cluster_index"
down_revision = "0029_add_frontier_strategy_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_topic_frontier_states_duplicate_cluster",
        "topic_frontier_states",
        ["duplicate_cluster_key"],
    )


def downgrade() -> None:
    op.drop_index("ix_topic_frontier_states_duplicate_cluster", table_name="topic_frontier_states")
