"""Add frontier worker leases."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0034_add_frontier_worker_leases"
down_revision = "0033_add_frontier_ready_queue"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_worker_leases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("worker_id", sa.String(length=160), nullable=False),
        sa.Column("shard_id", sa.Integer(), nullable=False),
        sa.Column("host_partition_id", sa.Integer(), nullable=True),
        sa.Column("lease_generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("renewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_duration_seconds", sa.Integer(), nullable=False),
        sa.Column("heartbeat_interval_seconds", sa.Integer(), nullable=False),
        sa.Column("transition_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("worker_set_hash", sa.String(length=64), nullable=True),
        sa.Column("lease_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("shard_id", name="uq_frontier_worker_leases_shard"),
    )
    op.create_index(
        "ix_frontier_worker_leases_status_expires",
        "frontier_worker_leases",
        ["status", "expires_at"],
    )
    op.create_index(
        "ix_frontier_worker_leases_worker",
        "frontier_worker_leases",
        ["worker_id", "status"],
    )
    op.create_index(
        "ix_frontier_worker_leases_worker_generation_status_expires",
        "frontier_worker_leases",
        ["worker_id", "lease_generation", "status", "expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_frontier_worker_leases_worker_generation_status_expires",
        table_name="frontier_worker_leases",
    )
    op.drop_index("ix_frontier_worker_leases_worker", table_name="frontier_worker_leases")
    op.drop_index("ix_frontier_worker_leases_status_expires", table_name="frontier_worker_leases")
    op.drop_table("frontier_worker_leases")
