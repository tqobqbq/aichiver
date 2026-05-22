"""Add frontier strategy versions."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "0029_add_frontier_strategy_versions"
down_revision = "0028_add_topic_learning_loop_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_strategy_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("version", sa.String(length=160), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="candidate"),
        sa.Column("descriptor_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_event_id", sa.Integer(), sa.ForeignKey("frontier_learning_events.id"), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("version", name="uq_frontier_strategy_versions_version"),
    )
    op.create_index(
        "ix_frontier_strategy_versions_name_status",
        "frontier_strategy_versions",
        ["name", "status"],
    )


def downgrade() -> None:
    op.drop_index("ix_frontier_strategy_versions_name_status", table_name="frontier_strategy_versions")
    op.drop_table("frontier_strategy_versions")
