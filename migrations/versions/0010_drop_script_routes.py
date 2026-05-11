"""Drop legacy script_routes table."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0010_drop_script_routes"
down_revision = "0009_cleanup_identity_workspace_schema"
branch_labels = None
depends_on = None


LEGACY_SCRIPT_ROUTE_TABLE = "script_routes"


def upgrade() -> None:
    op.drop_index("ix_script_routes_domain_status", table_name=LEGACY_SCRIPT_ROUTE_TABLE)
    op.drop_index("ix_script_routes_apex_domain", table_name=LEGACY_SCRIPT_ROUTE_TABLE)
    op.drop_index("ix_script_routes_script_id", table_name=LEGACY_SCRIPT_ROUTE_TABLE)
    op.drop_table(LEGACY_SCRIPT_ROUTE_TABLE)


def downgrade() -> None:
    op.create_table(
        LEGACY_SCRIPT_ROUTE_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("apex_domain", sa.String(length=255), nullable=False),
        sa.Column("script_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["script_id"], ["crawler_scripts.id"]),
    )
    op.create_index(
        "ix_script_routes_domain_status",
        LEGACY_SCRIPT_ROUTE_TABLE,
        ["apex_domain", "status"],
    )
    op.create_index("ix_script_routes_apex_domain", LEGACY_SCRIPT_ROUTE_TABLE, ["apex_domain"])
    op.create_index("ix_script_routes_script_id", LEGACY_SCRIPT_ROUTE_TABLE, ["script_id"])
