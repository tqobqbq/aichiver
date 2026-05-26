"""Add generated learning snapshot export work item claim metadata."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0084_add_generated_learning_snapshot_export_claims"
down_revision = "0083_add_generated_learning_snapshot_export_work_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("worker_id", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("claim_token_hash_prefix", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_work_items",
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_work_items_claim_expiry",
        "generated_learning_snapshot_export_work_items",
        ["export_status", "claim_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_learning_snapshot_export_work_items_claim_expiry",
        table_name="generated_learning_snapshot_export_work_items",
    )
    op.drop_column("generated_learning_snapshot_export_work_items", "attempt_count")
    op.drop_column("generated_learning_snapshot_export_work_items", "completed_at")
    op.drop_column("generated_learning_snapshot_export_work_items", "last_heartbeat_at")
    op.drop_column("generated_learning_snapshot_export_work_items", "claim_expires_at")
    op.drop_column("generated_learning_snapshot_export_work_items", "claimed_at")
    op.drop_column("generated_learning_snapshot_export_work_items", "claim_token_hash_prefix")
    op.drop_column("generated_learning_snapshot_export_work_items", "claim_token_hash")
    op.drop_column("generated_learning_snapshot_export_work_items", "worker_id")
