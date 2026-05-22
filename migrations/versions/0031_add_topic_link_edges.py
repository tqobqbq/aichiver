"""Add compact topic link edge aggregate."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0031_add_topic_link_edges"
down_revision = "0030_add_topic_frontier_duplicate_cluster_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "topic_link_edges",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("target_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("observation_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("first_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_topic_score", sa.Integer(), nullable=True),
        sa.Column("max_topic_score", sa.Integer(), nullable=True),
        sa.Column("last_scorer_version", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("source_url_id", "target_url_id", name="uq_topic_link_edges_source_target"),
    )
    op.create_index("ix_topic_link_edges_source", "topic_link_edges", ["source_url_id"])
    op.create_index("ix_topic_link_edges_target", "topic_link_edges", ["target_url_id"])
    op.create_index("ix_topic_link_edges_target_score", "topic_link_edges", ["target_url_id", "max_topic_score"])


def downgrade() -> None:
    op.drop_index("ix_topic_link_edges_target_score", table_name="topic_link_edges")
    op.drop_index("ix_topic_link_edges_target", table_name="topic_link_edges")
    op.drop_index("ix_topic_link_edges_source", table_name="topic_link_edges")
    op.drop_table("topic_link_edges")
