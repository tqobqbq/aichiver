"""Add search index worker fleet target claim metadata."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0064_add_search_index_worker_fleet_target_claims"
down_revision = "0063_add_search_index_worker_fleet_targets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("orchestrator_id_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("orchestrator_id_hash_prefix", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("result_status", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("last_error_kind", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "search_index_worker_fleet_targets",
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False),
    )
    op.create_index(
        "ix_search_index_worker_fleet_targets_claim_expires",
        "search_index_worker_fleet_targets",
        ["status", "claim_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_search_index_worker_fleet_targets_claim_expires",
        table_name="search_index_worker_fleet_targets",
    )
    op.drop_column("search_index_worker_fleet_targets", "max_attempts")
    op.drop_column("search_index_worker_fleet_targets", "attempt_count")
    op.drop_column("search_index_worker_fleet_targets", "last_error_kind")
    op.drop_column("search_index_worker_fleet_targets", "result_status")
    op.drop_column("search_index_worker_fleet_targets", "applied_at")
    op.drop_column("search_index_worker_fleet_targets", "completed_at")
    op.drop_column("search_index_worker_fleet_targets", "claim_expires_at")
    op.drop_column("search_index_worker_fleet_targets", "claimed_at")
    op.drop_column("search_index_worker_fleet_targets", "claim_token_hash")
    op.drop_column("search_index_worker_fleet_targets", "orchestrator_id_hash_prefix")
    op.drop_column("search_index_worker_fleet_targets", "orchestrator_id_hash")
