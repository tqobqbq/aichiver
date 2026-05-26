"""Add artifact storage cost allocation rules."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0097_add_artifact_storage_cost_allocation_rules"
down_revision = "0096_add_artifact_storage_invoice_line_summaries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_cost_allocation_rules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("rule_key", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("cost_scope_kind", sa.String(length=64), nullable=False),
        sa.Column("cost_scope_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("allocation_basis", sa.String(length=64), nullable=False),
        sa.Column("allocation_ratio", sa.Float(), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rule_status", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("rule_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("rule_key", name="uq_artifact_storage_cost_allocation_rules_key"),
    )
    op.create_index(
        "ix_artifact_storage_cost_allocation_rules_scope_status",
        "artifact_storage_cost_allocation_rules",
        ["cost_scope_kind", "rule_status", "effective_from"],
    )
    op.create_index(
        "ix_artifact_storage_cost_allocation_rules_provider_status",
        "artifact_storage_cost_allocation_rules",
        ["provider", "rule_status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_artifact_storage_cost_allocation_rules_provider_status",
        table_name="artifact_storage_cost_allocation_rules",
    )
    op.drop_index(
        "ix_artifact_storage_cost_allocation_rules_scope_status",
        table_name="artifact_storage_cost_allocation_rules",
    )
    op.drop_table("artifact_storage_cost_allocation_rules")
