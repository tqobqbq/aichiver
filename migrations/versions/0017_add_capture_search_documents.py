"""Add capture search documents."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0017_add_capture_search_documents"
down_revision = "0016_add_generated_script_run_sample_summaries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "capture_search_documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("capture_kind", sa.String(length=16), nullable=False),
        sa.Column("capture_id", sa.Integer(), nullable=False),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("original_url", sa.Text(), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("document", sa.Text(), nullable=False),
        sa.Column("indexed_fields_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("capture_kind", "capture_id", name="uq_capture_search_documents_capture"),
    )
    op.create_index("ix_capture_search_documents_url", "capture_search_documents", ["url_id"])
    op.create_index("ix_capture_search_documents_captured_at", "capture_search_documents", ["captured_at"])


def downgrade() -> None:
    op.drop_index("ix_capture_search_documents_captured_at", table_name="capture_search_documents")
    op.drop_index("ix_capture_search_documents_url", table_name="capture_search_documents")
    op.drop_table("capture_search_documents")
