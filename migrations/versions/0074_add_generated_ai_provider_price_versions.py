"""Add generated AI provider price versions."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0074_add_generated_ai_provider_price_versions"
down_revision = "0073_add_generated_ai_call_quota_created_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_ai_provider_price_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("price_version_key", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("price_version", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="USD"),
        sa.Column("input_token_price_per_million", sa.Float(), nullable=False, server_default="0"),
        sa.Column("output_token_price_per_million", sa.Float(), nullable=False, server_default="0"),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("price_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("price_version_key", name="uq_generated_ai_provider_price_versions_key"),
    )
    op.create_index(
        "ix_generated_ai_provider_price_versions_provider_model",
        "generated_ai_provider_price_versions",
        ["provider", "model", "status", "effective_from"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_ai_provider_price_versions_provider_model",
        table_name="generated_ai_provider_price_versions",
    )
    op.drop_table("generated_ai_provider_price_versions")
