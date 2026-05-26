"""Add generated learning snapshot export results."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0085_add_generated_learning_snapshot_export_results"
down_revision = "0084_add_generated_learning_snapshot_export_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_learning_snapshot_export_results",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("result_key", sa.String(length=160), nullable=False),
        sa.Column("work_item_id", sa.Integer(), nullable=True),
        sa.Column("work_item_key_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("snapshot_id", sa.String(length=96), nullable=False),
        sa.Column("export_window", sa.String(length=64), nullable=False),
        sa.Column("shard_id", sa.Integer(), nullable=False),
        sa.Column("export_kind", sa.String(length=64), nullable=False),
        sa.Column("result_status", sa.String(length=32), nullable=False),
        sa.Column("row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("training_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("holdout_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("labeled_holdout_row_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("byte_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("evidence_source", sa.String(length=120), nullable=False),
        sa.Column("artifact_digest_prefix", sa.String(length=32), nullable=True),
        sa.Column("manifest_digest_prefix", sa.String(length=32), nullable=True),
        sa.Column("worker_id_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("claim_token_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("result_key", name="uq_generated_learning_snapshot_export_results_key"),
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_results_snapshot_created",
        "generated_learning_snapshot_export_results",
        ["snapshot_id", "export_window", "export_kind", "created_at"],
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_results_status_created",
        "generated_learning_snapshot_export_results",
        ["result_status", "created_at"],
    )
    op.create_index(
        "ix_generated_learning_snapshot_export_results_digest_created",
        "generated_learning_snapshot_export_results",
        ["artifact_digest_prefix", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_learning_snapshot_export_results_digest_created",
        table_name="generated_learning_snapshot_export_results",
    )
    op.drop_index(
        "ix_generated_learning_snapshot_export_results_status_created",
        table_name="generated_learning_snapshot_export_results",
    )
    op.drop_index(
        "ix_generated_learning_snapshot_export_results_snapshot_created",
        table_name="generated_learning_snapshot_export_results",
    )
    op.drop_table("generated_learning_snapshot_export_results")
