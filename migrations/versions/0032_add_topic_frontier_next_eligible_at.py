"""Add compact next eligible timestamp to topic frontier state."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0032_add_topic_frontier_next_eligible_at"
down_revision = "0031_add_topic_link_edges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "topic_frontier_states",
        sa.Column("next_eligible_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        UPDATE topic_frontier_states
        SET next_eligible_at = CASE
            WHEN crawl_status = 'retry' THEN retry_after
            WHEN crawl_status = 'revisit' THEN revisit_after
            ELSE NULL
        END
        """
    )
    op.create_index(
        "ix_topic_frontier_states_status_next_eligible_priority",
        "topic_frontier_states",
        ["crawl_status", "next_eligible_at", "priority_score"],
    )


def downgrade() -> None:
    op.drop_index("ix_topic_frontier_states_status_next_eligible_priority", table_name="topic_frontier_states")
    op.drop_column("topic_frontier_states", "next_eligible_at")
