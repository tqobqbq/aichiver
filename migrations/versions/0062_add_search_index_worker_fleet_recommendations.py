"""Add search index worker fleet recommendations."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0062_add_search_index_worker_fleet_recommendations"
down_revision = "0061_add_search_index_worker_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "search_index_worker_fleet_recommendations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("recommendation_key", sa.String(length=96), nullable=False),
        sa.Column("worker_group", sa.String(length=96), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="recorded"),
        sa.Column("readiness_status", sa.String(length=16), nullable=False),
        sa.Column("recommended_action", sa.String(length=96), nullable=False),
        sa.Column("recommended_worker_count", sa.Integer(), nullable=False),
        sa.Column("healthy_worker_count", sa.Integer(), nullable=False),
        sa.Column("worker_gap_count", sa.Integer(), nullable=False),
        sa.Column("ready_backlog_count", sa.Integer(), nullable=False),
        sa.Column("observed_workload_count", sa.Integer(), nullable=False),
        sa.Column("target_ready_backlog_per_worker", sa.Integer(), nullable=False),
        sa.Column("max_recommended_worker_count", sa.Integer(), nullable=False),
        sa.Column("recommendation_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "recommendation_key",
            name="uq_search_index_worker_fleet_recommendations_key",
        ),
    )
    op.create_index(
        "ix_search_index_worker_fleet_recommendations_group_created",
        "search_index_worker_fleet_recommendations",
        ["worker_group", "created_at"],
    )
    op.create_index(
        "ix_search_index_worker_fleet_recommendations_status_created",
        "search_index_worker_fleet_recommendations",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_search_index_worker_fleet_recommendations_action_created",
        "search_index_worker_fleet_recommendations",
        ["recommended_action", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_search_index_worker_fleet_recommendations_action_created",
        table_name="search_index_worker_fleet_recommendations",
    )
    op.drop_index(
        "ix_search_index_worker_fleet_recommendations_status_created",
        table_name="search_index_worker_fleet_recommendations",
    )
    op.drop_index(
        "ix_search_index_worker_fleet_recommendations_group_created",
        table_name="search_index_worker_fleet_recommendations",
    )
    op.drop_table("search_index_worker_fleet_recommendations")
