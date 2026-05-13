"""Add created_at to codebook tables.

Revision ID: 0020_add_codebook_created_at
Revises: 0019_add_frontier_leases
Create Date: 2026-05-12
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0020_add_codebook_created_at"
down_revision = "0019_add_frontier_leases"
branch_labels = None
depends_on = None


_CODEBOOK_TABLES = (
    "scheme_codes",
    "request_method_codes",
    "content_type_codes",
)


def upgrade() -> None:
    for table_name in _CODEBOOK_TABLES:
        op.add_column(
            table_name,
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )


def downgrade() -> None:
    for table_name in reversed(_CODEBOOK_TABLES):
        op.drop_column(table_name, "created_at")
