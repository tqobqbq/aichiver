"""Drop the active-plan due-time index.

Revision ID: 0100_drop_crawl_plans_due_index
Revises: 0099_final_schema
"""

from alembic import op


revision = "0100_drop_crawl_plans_due_index"
down_revision = "0099_final_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Fresh databases already omit this index because 0099 creates current ORM
    # metadata.  ``if_exists`` keeps that path idempotent while physically
    # removing the index from databases that executed an older 0099 snapshot.
    op.drop_index("ix_crawl_plans_due", table_name="crawl_plans", if_exists=True)


def downgrade() -> None:
    op.create_index(
        "ix_crawl_plans_due",
        "crawl_plans",
        ["status", "next_run_at"],
        unique=False,
    )
