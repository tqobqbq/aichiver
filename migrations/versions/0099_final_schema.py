"""Create the final WebArchiver schema."""

from alembic import op

from webarchiver.db.models import Base

revision = "0099_final_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
