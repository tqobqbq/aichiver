"""Add generated AI budget approvals."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0076_add_generated_ai_budget_approvals"
down_revision = "0075_add_generated_ai_provider_billing_reconciliations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_ai_budget_approvals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("approval_key", sa.String(length=160), nullable=False),
        sa.Column("budget_scope", sa.String(length=80), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="USD"),
        sa.Column("budget_period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("budget_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_budget", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_budget", sa.Float(), nullable=False, server_default="0"),
        sa.Column("approval_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("requested_by_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("approved_by_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("approval_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("approval_key", name="uq_generated_ai_budget_approvals_key"),
    )
    op.create_index(
        "ix_generated_ai_budget_approvals_scope_status_period",
        "generated_ai_budget_approvals",
        ["budget_scope", "approval_status", "budget_period_start", "budget_period_end"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_ai_budget_approvals_scope_status_period",
        table_name="generated_ai_budget_approvals",
    )
    op.drop_table("generated_ai_budget_approvals")
