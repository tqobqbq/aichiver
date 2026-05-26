"""Add frontier worker lease liveness notification claim metadata."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0092_add_frontier_worker_lease_liveness_notification_claims"
down_revision = "0091_add_frontier_worker_lease_liveness_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "frontier_worker_lease_liveness_notifications",
        sa.Column("claimed_by", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "frontier_worker_lease_liveness_notifications",
        sa.Column("claimed_by_hash_prefix", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "frontier_worker_lease_liveness_notifications",
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "frontier_worker_lease_liveness_notifications",
        sa.Column("claim_token_hash_prefix", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "frontier_worker_lease_liveness_notifications",
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "frontier_worker_lease_liveness_notifications",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_frontier_worker_lease_liveness_notifications_claim",
        "frontier_worker_lease_liveness_notifications",
        ["claimed_by_hash_prefix", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_frontier_worker_lease_liveness_notifications_claim",
        table_name="frontier_worker_lease_liveness_notifications",
    )
    op.drop_column("frontier_worker_lease_liveness_notifications", "lease_expires_at")
    op.drop_column("frontier_worker_lease_liveness_notifications", "claimed_at")
    op.drop_column("frontier_worker_lease_liveness_notifications", "claim_token_hash_prefix")
    op.drop_column("frontier_worker_lease_liveness_notifications", "claim_token_hash")
    op.drop_column("frontier_worker_lease_liveness_notifications", "claimed_by_hash_prefix")
    op.drop_column("frontier_worker_lease_liveness_notifications", "claimed_by")
