"""Align script status names with rollout terminology."""

from alembic import op

revision = "0008_align_script_status_names"
down_revision = "0007_align_route_package_status_names"
branch_labels = None
depends_on = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if _is_postgresql():
        op.execute("ALTER TYPE script_status RENAME VALUE 'reviewed' TO 'validated'")
        return

    op.execute("UPDATE crawler_scripts SET status = 'validated' WHERE status = 'reviewed'")


def downgrade() -> None:
    if _is_postgresql():
        op.execute("ALTER TYPE script_status RENAME VALUE 'validated' TO 'reviewed'")
        return

    op.execute("UPDATE crawler_scripts SET status = 'reviewed' WHERE status = 'validated'")
