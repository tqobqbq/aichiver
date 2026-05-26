"""Add artifact storage inventory manifest run ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0053_add_artifact_storage_inventory_manifest_runs"
down_revision = "0052_add_artifact_storage_fixity_work_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_inventory_manifest_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("manifest_run_key", sa.String(length=96), nullable=False),
        sa.Column("run_id", sa.String(length=96), nullable=False),
        sa.Column("worker_id", sa.String(length=255), nullable=True),
        sa.Column("inventory_cursor", sa.String(length=96), nullable=False),
        sa.Column("manifest_key_hash", sa.String(length=64), nullable=False),
        sa.Column("manifest_key_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("manifest_format", sa.String(length=16), nullable=False),
        sa.Column("prefix_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("complete_manifest", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ingest_status", sa.String(length=32), nullable=False),
        sa.Column("manifest_bytes_read", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("manifest_row_scan_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("inventory_object_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active_reference_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("referenced_inventory_key_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("orphan_candidate_key_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("missing_reference_key_count", sa.Integer(), nullable=True),
        sa.Column("manifest_summary_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("manifest_run_key", name="uq_artifact_storage_inventory_manifest_runs_key"),
    )
    op.create_index(
        "ix_artifact_storage_inventory_manifest_runs_run",
        "artifact_storage_inventory_manifest_runs",
        ["run_id", "id"],
    )
    op.create_index(
        "ix_artifact_storage_inventory_manifest_runs_manifest",
        "artifact_storage_inventory_manifest_runs",
        ["manifest_key_hash", "created_at"],
    )
    op.create_index(
        "ix_artifact_storage_inventory_manifest_runs_cursor",
        "artifact_storage_inventory_manifest_runs",
        ["inventory_cursor", "created_at"],
    )
    op.create_index(
        "ix_artifact_storage_inventory_manifest_runs_status_created",
        "artifact_storage_inventory_manifest_runs",
        ["ingest_status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_artifact_storage_inventory_manifest_runs_status_created",
        table_name="artifact_storage_inventory_manifest_runs",
    )
    op.drop_index(
        "ix_artifact_storage_inventory_manifest_runs_cursor",
        table_name="artifact_storage_inventory_manifest_runs",
    )
    op.drop_index(
        "ix_artifact_storage_inventory_manifest_runs_manifest",
        table_name="artifact_storage_inventory_manifest_runs",
    )
    op.drop_index(
        "ix_artifact_storage_inventory_manifest_runs_run",
        table_name="artifact_storage_inventory_manifest_runs",
    )
    op.drop_table("artifact_storage_inventory_manifest_runs")
