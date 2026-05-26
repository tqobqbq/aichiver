"""Add search index worker fleet targets."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0063_add_search_index_worker_fleet_targets"
down_revision = "0062_add_search_index_worker_fleet_recommendations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "search_index_worker_fleet_targets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("target_key", sa.String(length=96), nullable=False),
        sa.Column("worker_group", sa.String(length=96), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("orchestration_action", sa.String(length=64), nullable=False),
        sa.Column("desired_worker_count", sa.Integer(), nullable=False),
        sa.Column("current_worker_count", sa.Integer(), nullable=False),
        sa.Column("min_worker_count", sa.Integer(), nullable=False),
        sa.Column("max_worker_count", sa.Integer(), nullable=False),
        sa.Column("source_recommendation_id", sa.Integer(), nullable=True),
        sa.Column("source_recommendation_key_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("recommended_action", sa.String(length=96), nullable=False),
        sa.Column("recommended_worker_count", sa.Integer(), nullable=False),
        sa.Column("healthy_worker_count", sa.Integer(), nullable=False),
        sa.Column("worker_gap_count", sa.Integer(), nullable=False),
        sa.Column("ready_backlog_count", sa.Integer(), nullable=False),
        sa.Column("target_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["source_recommendation_id"],
            ["search_index_worker_fleet_recommendations.id"],
        ),
        sa.UniqueConstraint("target_key", name="uq_search_index_worker_fleet_targets_key"),
    )
    op.create_index(
        "ix_search_index_worker_fleet_targets_group_created",
        "search_index_worker_fleet_targets",
        ["worker_group", "created_at"],
    )
    op.create_index(
        "ix_search_index_worker_fleet_targets_status_created",
        "search_index_worker_fleet_targets",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_search_index_worker_fleet_targets_action_created",
        "search_index_worker_fleet_targets",
        ["orchestration_action", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_search_index_worker_fleet_targets_action_created",
        table_name="search_index_worker_fleet_targets",
    )
    op.drop_index(
        "ix_search_index_worker_fleet_targets_status_created",
        table_name="search_index_worker_fleet_targets",
    )
    op.drop_index(
        "ix_search_index_worker_fleet_targets_group_created",
        table_name="search_index_worker_fleet_targets",
    )
    op.drop_table("search_index_worker_fleet_targets")
