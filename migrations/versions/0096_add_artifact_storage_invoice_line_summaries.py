"""Add artifact storage invoice line summary ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0096_add_artifact_storage_invoice_line_summaries"
down_revision = "0095_add_artifact_storage_cost_allocations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_invoice_line_summaries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("invoice_line_key", sa.String(length=160), nullable=False),
        sa.Column("invoice_source_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("invoice_line_identifier_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("storage_backend", sa.String(length=64), nullable=False),
        sa.Column("storage_class", sa.String(length=64), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("billing_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("billing_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invoice_line_kind", sa.String(length=64), nullable=False),
        sa.Column("usage_unit", sa.String(length=64), nullable=False),
        sa.Column("usage_quantity", sa.Float(), nullable=False),
        sa.Column("billed_cost", sa.Float(), nullable=False),
        sa.Column("line_status", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("invoice_line_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("invoice_line_key", name="uq_artifact_storage_invoice_line_summaries_key"),
    )
    op.create_index(
        "ix_artifact_storage_invoice_line_summaries_provider_period",
        "artifact_storage_invoice_line_summaries",
        ["provider", "billing_period_start", "billing_period_end"],
    )
    op.create_index(
        "ix_artifact_storage_invoice_line_summaries_source",
        "artifact_storage_invoice_line_summaries",
        ["invoice_source_hash_prefix", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_artifact_storage_invoice_line_summaries_source",
        table_name="artifact_storage_invoice_line_summaries",
    )
    op.drop_index(
        "ix_artifact_storage_invoice_line_summaries_provider_period",
        table_name="artifact_storage_invoice_line_summaries",
    )
    op.drop_table("artifact_storage_invoice_line_summaries")
