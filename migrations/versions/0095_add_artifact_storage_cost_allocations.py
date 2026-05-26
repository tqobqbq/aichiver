"""Add artifact storage cost allocation ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0095_add_artifact_storage_cost_allocations"
down_revision = "0094_add_artifact_storage_billing_reconciliations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_cost_allocations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("allocation_key", sa.String(length=160), nullable=False),
        sa.Column("reconciliation_key_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("storage_backend", sa.String(length=64), nullable=False),
        sa.Column("storage_class", sa.String(length=64), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("billing_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("billing_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cost_scope_kind", sa.String(length=64), nullable=False),
        sa.Column("cost_scope_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("allocation_basis", sa.String(length=64), nullable=False),
        sa.Column("allocation_ratio", sa.Float(), nullable=False),
        sa.Column("allocated_cost", sa.Float(), nullable=False),
        sa.Column("source_cost", sa.Float(), nullable=False),
        sa.Column("allocation_status", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("allocation_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("allocation_key", name="uq_artifact_storage_cost_allocations_key"),
    )
    op.create_index(
        "ix_artifact_storage_cost_allocations_scope_period",
        "artifact_storage_cost_allocations",
        ["cost_scope_kind", "cost_scope_hash_prefix", "billing_period_start", "billing_period_end"],
    )
    op.create_index(
        "ix_artifact_storage_cost_allocations_reconciliation",
        "artifact_storage_cost_allocations",
        ["reconciliation_key_hash_prefix", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_artifact_storage_cost_allocations_reconciliation", table_name="artifact_storage_cost_allocations")
    op.drop_index("ix_artifact_storage_cost_allocations_scope_period", table_name="artifact_storage_cost_allocations")
    op.drop_table("artifact_storage_cost_allocations")
