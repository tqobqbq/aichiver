"""Add artifact storage billing reconciliation ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0094_add_artifact_storage_billing_reconciliations"
down_revision = "0093_add_artifact_storage_price_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_billing_reconciliations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("reconciliation_key", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("storage_backend", sa.String(length=64), nullable=False),
        sa.Column("storage_class", sa.String(length=64), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("billing_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("billing_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_billed_cost", sa.Float(), nullable=False),
        sa.Column("ledger_estimated_cost", sa.Float(), nullable=False),
        sa.Column("cost_delta", sa.Float(), nullable=False),
        sa.Column("cost_delta_ratio", sa.Float(), nullable=True),
        sa.Column("price_version_count", sa.Integer(), nullable=False),
        sa.Column("missing_price_count", sa.Integer(), nullable=False),
        sa.Column("observed_storage_bytes_total", sa.BigInteger(), nullable=False),
        sa.Column("observed_request_operation_count", sa.BigInteger(), nullable=False),
        sa.Column("observed_inventory_scan_object_count", sa.BigInteger(), nullable=False),
        sa.Column("observed_fixity_read_bytes_total", sa.BigInteger(), nullable=False),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("reconciliation_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reconciliation_key", name="uq_artifact_storage_billing_reconciliations_key"),
    )
    op.create_index(
        "ix_artifact_storage_billing_reconciliations_provider_period",
        "artifact_storage_billing_reconciliations",
        ["provider", "billing_period_start", "billing_period_end"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_artifact_storage_billing_reconciliations_provider_period",
        table_name="artifact_storage_billing_reconciliations",
    )
    op.drop_table("artifact_storage_billing_reconciliations")
