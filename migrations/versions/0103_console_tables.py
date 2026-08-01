"""Operator-console tables: runtime settings overlay, LLM jobs, human labels.

Revision ID: 0103_console_tables
Revises: 0102_drop_url_content_signature
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from webarchiver.db.models import Base

revision = "0103_console_tables"
down_revision = "0102_drop_url_content_signature"
branch_labels = None
depends_on = None

_TABLES = ("runtime_settings", "llm_jobs", "human_labels")


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    tables = [Base.metadata.tables[name] for name in _TABLES if name not in existing]
    if tables:
        Base.metadata.create_all(bind=bind, tables=tables)
    remaining = set(_TABLES) - set(sa.inspect(bind).get_table_names())
    if remaining:
        raise RuntimeError(f"0103 upgrade did not create tables: {sorted(remaining)}")


def downgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    for name in reversed(_TABLES):
        if name in existing:
            op.drop_table(name)
    if bind.dialect.name == "postgresql":
        for enum_name in ("llm_job_kind", "llm_job_status", "human_label_kind"):
            bind.execute(sa.text(f"DROP TYPE IF EXISTS {enum_name}"))
