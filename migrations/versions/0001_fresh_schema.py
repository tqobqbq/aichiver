"""Create the fresh schema from its single ORM source.

There is no deployed predecessor, compatibility migration, or downgrade.
"""

from alembic import op

from aichiver.db.schema import create_schema

revision = "0001_fresh_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    create_schema(op.get_bind())
