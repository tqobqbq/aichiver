"""Cross-process apex fixed-window rate-limit coordination.

Revision ID: 0104_global_apex_rate_limits
Revises: 0103_console_tables
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from webarchiver.db.models import Base


revision = "0104_global_apex_rate_limits"
down_revision = "0103_console_tables"
branch_labels = None
depends_on = None

_TABLE = "apex_rate_limit_windows"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table(_TABLE):
        Base.metadata.tables[_TABLE].create(bind=bind)
    if not sa.inspect(bind).has_table(_TABLE):
        raise RuntimeError(f"0104 upgrade did not create {_TABLE}")


def downgrade() -> None:
    bind = op.get_bind()
    if sa.inspect(bind).has_table(_TABLE):
        op.drop_table(_TABLE)
