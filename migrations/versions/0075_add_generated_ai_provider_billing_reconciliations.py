"""Add generated AI provider billing reconciliations."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0075_add_generated_ai_provider_billing_reconciliations"
down_revision = "0074_add_generated_ai_provider_price_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_ai_provider_billing_reconciliations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reconciliation_key", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="USD"),
        sa.Column("billing_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("billing_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider_billed_cost", sa.Float(), nullable=False, server_default="0"),
        sa.Column("ledger_estimated_cost", sa.Float(), nullable=False, server_default="0"),
        sa.Column("cost_delta", sa.Float(), nullable=False, server_default="0"),
        sa.Column("cost_delta_ratio", sa.Float(), nullable=True),
        sa.Column("ledger_entry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("priced_ledger_entry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("missing_price_entry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ledger_truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reconciliation_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("reconciliation_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "reconciliation_key",
            name="uq_generated_ai_provider_billing_reconciliations_key",
        ),
    )
    op.create_index(
        "ix_generated_ai_provider_billing_reconciliations_provider_period",
        "generated_ai_provider_billing_reconciliations",
        ["provider", "billing_period_start", "billing_period_end"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_ai_provider_billing_reconciliations_provider_period",
        table_name="generated_ai_provider_billing_reconciliations",
    )
    op.drop_table("generated_ai_provider_billing_reconciliations")
