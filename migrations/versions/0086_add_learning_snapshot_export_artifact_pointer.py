"""Add learning snapshot export artifact pointer."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0086_add_learning_snapshot_export_artifact_pointer"
down_revision = "0085_add_generated_learning_snapshot_export_results"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generated_learning_snapshot_export_results",
        sa.Column("artifact_storage_key", sa.Text(), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_results",
        sa.Column("artifact_storage_key_hash_prefix", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "generated_learning_snapshot_export_results",
        sa.Column("artifact_size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(
        "generated_learning_snapshot_export_results",
        sa.Column("artifact_content_type", sa.String(length=120), nullable=True),
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_results_storage_key_hash",
        "generated_learning_snapshot_export_results",
        ["artifact_storage_key_hash_prefix", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_learning_snapshot_export_results_storage_key_hash",
        table_name="generated_learning_snapshot_export_results",
    )
    op.drop_column("generated_learning_snapshot_export_results", "artifact_content_type")
    op.drop_column("generated_learning_snapshot_export_results", "artifact_size_bytes")
    op.drop_column("generated_learning_snapshot_export_results", "artifact_storage_key_hash_prefix")
    op.drop_column("generated_learning_snapshot_export_results", "artifact_storage_key")
