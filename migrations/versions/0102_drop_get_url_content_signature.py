"""Remove the unused page-content signature column.

Revision ID: 0102_drop_url_content_signature
Revises: 0101_site_ai_record_identity
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "0102_drop_url_content_signature"
down_revision = "0101_site_ai_record_identity"
branch_labels = None
depends_on = None


_TABLE = "get_urls"
_COLUMN = "content_signature"


def upgrade() -> None:
    state = _column_state()
    if state == "present":
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_column(_COLUMN)
    if _column_state() != "absent":
        raise RuntimeError("0102 upgrade did not remove get_urls.content_signature")


def downgrade() -> None:
    if _column_state() != "absent":
        raise RuntimeError("cannot downgrade from an unexpected 0102 schema")
    with op.batch_alter_table(_TABLE) as batch:
        batch.add_column(sa.Column(_COLUMN, sa.String(length=64), nullable=True))
    if _column_state() != "present":
        raise RuntimeError("0102 downgrade did not restore get_urls.content_signature")


def _column_state() -> str:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE):
        raise RuntimeError(f"missing required table {_TABLE!r}")
    columns = [
        column
        for column in inspector.get_columns(_TABLE)
        if column.get("name") == _COLUMN
    ]
    if not columns:
        return "absent"
    if len(columns) != 1:
        raise RuntimeError(f"multiple {_TABLE}.{_COLUMN} columns were reflected")
    column = columns[0]
    column_type = column.get("type")
    if (
        isinstance(column_type, sa.String)
        and column_type.length == 64
        and column.get("nullable") is True
    ):
        return "present"
    raise RuntimeError(
        "cannot migrate get_urls.content_signature: expected nullable VARCHAR(64)"
    )
