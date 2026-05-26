"""Add capture search document PostgreSQL FTS vector."""

from alembic import op

revision = "0099_add_capture_search_document_search_vector"
down_revision = "0098_add_host_budget_state_adaptive_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE capture_search_documents "
        "ADD COLUMN IF NOT EXISTS search_vector tsvector"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_capture_search_documents_search_vector "
        "ON capture_search_documents USING gin (search_vector)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_capture_search_documents_search_vector")
    op.execute(
        "ALTER TABLE capture_search_documents "
        "DROP COLUMN IF EXISTS search_vector"
    )
