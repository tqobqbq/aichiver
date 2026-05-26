"""Add generated site crawler payload LSH band ledger."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "0058_add_generated_site_crawler_payload_lsh_bands"
down_revision = "0057_add_generated_site_crawler_payload_global_signature_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_payload_lsh_bands",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("payload_id", sa.Integer(), nullable=False),
        sa.Column("site_crawler_id", sa.Integer(), nullable=False),
        sa.Column("generated_run_id", sa.Integer(), nullable=False),
        sa.Column("content_signature", sa.String(length=71), nullable=False),
        sa.Column("band_index", sa.Integer(), nullable=False),
        sa.Column("band_hash", sa.String(length=64), nullable=False),
        sa.Column("shingle_count", sa.Integer(), nullable=False),
        sa.Column("minhash_permutation_count", sa.Integer(), nullable=False),
        sa.Column("lsh_band_count", sa.Integer(), nullable=False),
        sa.Column("signature_digest_prefix", sa.String(length=16), nullable=False),
        sa.Column("band_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["generated_run_id"], ["generated_script_runs.id"]),
        sa.ForeignKeyConstraint(["payload_id"], ["generated_site_crawler_payloads.id"]),
        sa.ForeignKeyConstraint(["site_crawler_id"], ["generated_site_crawlers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "payload_id",
            "band_index",
            name="uq_generated_site_crawler_payload_lsh_bands_payload_band",
        ),
    )
    op.create_index(
        "ix_generated_site_crawler_payload_lsh_bands_band",
        "generated_site_crawler_payload_lsh_bands",
        ["band_index", "band_hash", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_lsh_bands_crawler_band",
        "generated_site_crawler_payload_lsh_bands",
        ["site_crawler_id", "band_index", "band_hash"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_lsh_bands_payload",
        "generated_site_crawler_payload_lsh_bands",
        ["payload_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_payload_lsh_bands_payload",
        table_name="generated_site_crawler_payload_lsh_bands",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_lsh_bands_crawler_band",
        table_name="generated_site_crawler_payload_lsh_bands",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_lsh_bands_band",
        table_name="generated_site_crawler_payload_lsh_bands",
    )
    op.drop_table("generated_site_crawler_payload_lsh_bands")
