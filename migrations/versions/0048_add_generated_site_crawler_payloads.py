"""Add generated site crawler useful payload ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0048_add_generated_site_crawler_payloads"
down_revision = "0047_add_artifact_payload_contract_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_payloads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("site_crawler_id", sa.Integer(), sa.ForeignKey("generated_site_crawlers.id"), nullable=False),
        sa.Column("generated_run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=False),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=False),
        sa.Column("source_capture_kind", sa.String(length=16), nullable=True),
        sa.Column("source_capture_id", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("payload_storage_key", sa.Text(), nullable=True),
        sa.Column("payload_digest", sa.String(length=71), nullable=True),
        sa.Column("payload_size_bytes", sa.Integer(), nullable=True),
        sa.Column("payload_content_type", sa.String(length=120), nullable=True),
        sa.Column("payload_kind", sa.String(length=64), nullable=False),
        sa.Column("payload_role", sa.String(length=32), nullable=False),
        sa.Column("payload_storage_backend", sa.String(length=64), nullable=False),
        sa.Column("payload_hash_algorithm", sa.String(length=32), nullable=False),
        sa.Column("content_signature_algorithm", sa.String(length=64), nullable=True),
        sa.Column("content_signature", sa.String(length=71), nullable=True),
        sa.Column(
            "duplicate_of_payload_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_payloads.id"),
            nullable=True,
        ),
        sa.Column("near_duplicate_decision", sa.String(length=32), nullable=True),
        sa.Column("storage_decision", sa.String(length=32), nullable=False),
        sa.Column("decision_reason", sa.String(length=120), nullable=False),
        sa.Column("template_noise_ratio", sa.Float(), nullable=True),
        sa.Column("source_response_digest", sa.String(length=71), nullable=True),
        sa.Column("schema_version", sa.String(length=64), nullable=True),
        sa.Column("selector_version", sa.String(length=64), nullable=True),
        sa.Column("storage_policy_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("provenance_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_generated_site_crawler_payloads_idempotency_key"),
    )
    op.create_index(
        "ix_generated_site_crawler_payloads_crawler_created",
        "generated_site_crawler_payloads",
        ["site_crawler_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payloads_run_decision",
        "generated_site_crawler_payloads",
        ["generated_run_id", "storage_decision"],
    )
    op.create_index(
        "ix_generated_site_crawler_payloads_digest",
        "generated_site_crawler_payloads",
        ["payload_digest", "payload_size_bytes"],
    )
    op.create_index(
        "ix_generated_site_crawler_payloads_signature",
        "generated_site_crawler_payloads",
        ["site_crawler_id", "content_signature", "storage_decision"],
    )
    op.create_index(
        "ix_generated_site_crawler_payloads_duplicate_of",
        "generated_site_crawler_payloads",
        ["duplicate_of_payload_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_site_crawler_payloads_duplicate_of", table_name="generated_site_crawler_payloads")
    op.drop_index("ix_generated_site_crawler_payloads_signature", table_name="generated_site_crawler_payloads")
    op.drop_index("ix_generated_site_crawler_payloads_digest", table_name="generated_site_crawler_payloads")
    op.drop_index("ix_generated_site_crawler_payloads_run_decision", table_name="generated_site_crawler_payloads")
    op.drop_index("ix_generated_site_crawler_payloads_crawler_created", table_name="generated_site_crawler_payloads")
    op.drop_table("generated_site_crawler_payloads")
