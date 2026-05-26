"""Add generated AI call quota created index."""

from __future__ import annotations

from alembic import op


revision = "0073_add_generated_ai_call_quota_created_index"
down_revision = "0072_add_generated_ai_call_quota_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_generated_ai_call_quota_ledger_created",
        "generated_ai_call_quota_ledger",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_ai_call_quota_ledger_created", table_name="generated_ai_call_quota_ledger")
