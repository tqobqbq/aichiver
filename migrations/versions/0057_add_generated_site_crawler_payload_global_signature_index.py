"""Add global signature index for generated site crawler payload dedupe."""

from alembic import op


revision = "0057_add_generated_site_crawler_payload_global_signature_index"
down_revision = "0056_add_frontier_attempt_cold_export_manifests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_generated_site_crawler_payloads_global_signature",
        "generated_site_crawler_payloads",
        ["content_signature", "storage_decision", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_payloads_global_signature",
        table_name="generated_site_crawler_payloads",
    )
