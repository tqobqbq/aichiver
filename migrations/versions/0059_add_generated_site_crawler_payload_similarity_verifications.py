"""Add generated site crawler payload similarity verification ledger."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "0059_add_generated_site_crawler_payload_similarity_verifications"
down_revision = "0058_add_generated_site_crawler_payload_lsh_bands"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_payload_similarity_verifications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("verification_key", sa.String(length=160), nullable=False),
        sa.Column("payload_id", sa.Integer(), nullable=False),
        sa.Column("candidate_payload_id", sa.Integer(), nullable=False),
        sa.Column("site_crawler_id", sa.Integer(), nullable=True),
        sa.Column("candidate_site_crawler_id", sa.Integer(), nullable=True),
        sa.Column("source_profile", sa.String(length=120), nullable=False),
        sa.Column("verification_status", sa.String(length=64), nullable=False),
        sa.Column("similarity_score", sa.Float(), nullable=True),
        sa.Column("similarity_bucket", sa.String(length=32), nullable=False),
        sa.Column("shared_lsh_band_count", sa.Integer(), nullable=True),
        sa.Column("lsh_band_overlap_ratio", sa.Float(), nullable=True),
        sa.Column("max_payload_bytes", sa.Integer(), nullable=False),
        sa.Column("payload_read_bytes", sa.Integer(), nullable=False),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["candidate_payload_id"], ["generated_site_crawler_payloads.id"]),
        sa.ForeignKeyConstraint(["candidate_site_crawler_id"], ["generated_site_crawlers.id"]),
        sa.ForeignKeyConstraint(["payload_id"], ["generated_site_crawler_payloads.id"]),
        sa.ForeignKeyConstraint(["site_crawler_id"], ["generated_site_crawlers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "verification_key",
            name="uq_generated_site_crawler_payload_similarity_verifications_key",
        ),
    )
    op.create_index(
        "ix_generated_site_crawler_payload_similarity_verifications_payload",
        "generated_site_crawler_payload_similarity_verifications",
        ["payload_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_similarity_verifications_candidate",
        "generated_site_crawler_payload_similarity_verifications",
        ["candidate_payload_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_similarity_verifications_status",
        "generated_site_crawler_payload_similarity_verifications",
        ["verification_status", "similarity_bucket", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_payload_similarity_verifications_status",
        table_name="generated_site_crawler_payload_similarity_verifications",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_similarity_verifications_candidate",
        table_name="generated_site_crawler_payload_similarity_verifications",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_similarity_verifications_payload",
        table_name="generated_site_crawler_payload_similarity_verifications",
    )
    op.drop_table("generated_site_crawler_payload_similarity_verifications")
