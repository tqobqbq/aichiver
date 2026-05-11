"""Clean up removed identity and workspace schema objects."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0009_cleanup_identity_workspace_schema"
down_revision = "0008_align_script_status_names"
branch_labels = None
depends_on = None


LEGACY_IDENTITY_TABLES = (
    "audit_logs",
    "access_tokens",
    "plan_limits",
    "workspace_members",
    "workspaces",
    "users",
)

LEGACY_WORKSPACE_COLUMNS = (
    ("apex_domains", "workspace_id"),
    ("full_domains", "workspace_id"),
    ("get_artifacts", "workspace_id"),
    ("post_artifacts", "workspace_id"),
    ("urls", "workspace_id"),
    ("get_captures", "workspace_id"),
    ("post_captures", "workspace_id"),
    ("browser_sessions", "workspace_id"),
    ("browser_sessions", "user_id"),
    ("browser_session_events", "workspace_id"),
    ("session_credentials", "workspace_id"),
    ("session_credentials", "user_id"),
    ("script_routes", "workspace_id"),
    ("script_routes", "created_by"),
    ("script_routes", "reviewed_by"),
    ("crawler_scripts", "reviewed_by"),
)

_LEGACY_IDENTITY_ENUM_TYPES = (
    "token_kind",
    "plan_limit_user_level",
    "workspace_role",
    "user_level",
)


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _drop_legacy_identity_enum_types() -> None:
    if not _is_postgresql():
        return
    bind = op.get_bind()
    for enum_name in _LEGACY_IDENTITY_ENUM_TYPES:
        postgresql.ENUM(name=enum_name).drop(bind, checkfirst=True)


def upgrade() -> None:
    op.drop_index("ix_urls_workspace_domain", table_name="urls")
    op.drop_index("ix_script_routes_workspace_domain_status", table_name="script_routes")
    op.drop_index("ix_script_routes_workspace_id", table_name="script_routes")

    with op.batch_alter_table("apex_domains") as batch:
        batch.drop_constraint("uq_apex_domain_workspace_host", type_="unique")
        batch.drop_column("workspace_id")
        batch.create_unique_constraint("uq_apex_domain_host", ["apex_hostname"])

    with op.batch_alter_table("full_domains") as batch:
        batch.drop_constraint("uq_full_domain_workspace_parts", type_="unique")
        batch.drop_column("workspace_id")
        batch.create_unique_constraint("uq_full_domain_parts", ["apex_domain_id", "subdomain"])

    for table_name, column_name in LEGACY_WORKSPACE_COLUMNS:
        if table_name in {"apex_domains", "full_domains"}:
            continue
        with op.batch_alter_table(table_name) as batch:
            batch.drop_column(column_name)

    with op.batch_alter_table("crawler_scripts") as batch:
        batch.alter_column(
            "reviewer_at",
            new_column_name="reviewed_at",
            existing_type=sa.DateTime(timezone=True),
        )
        batch.drop_column("reviewed_by")
        batch.add_column(sa.Column("review_note", sa.Text(), nullable=True))

    op.create_index(
        "ix_script_routes_domain_status",
        "script_routes",
        ["apex_domain", "status"],
    )

    for table_name in LEGACY_IDENTITY_TABLES:
        op.drop_table(table_name)

    _drop_legacy_identity_enum_types()


def downgrade() -> None:
    op.drop_index("ix_script_routes_domain_status", table_name="script_routes")

    for table_name, column_name in reversed(LEGACY_WORKSPACE_COLUMNS):
        if table_name in {"crawler_scripts", "apex_domains", "full_domains"}:
            continue
        if column_name.endswith("_by") or column_name == "user_id":
            column = sa.Column(column_name, sa.Integer(), nullable=True)
        else:
            column = sa.Column(column_name, sa.Integer(), nullable=True)
        with op.batch_alter_table(table_name) as batch:
            batch.add_column(column)

    with op.batch_alter_table("apex_domains") as batch:
        batch.add_column(sa.Column("workspace_id", sa.Integer(), nullable=True))

    with op.batch_alter_table("full_domains") as batch:
        batch.add_column(sa.Column("workspace_id", sa.Integer(), nullable=True))

    with op.batch_alter_table("crawler_scripts") as batch:
        batch.drop_column("review_note")
        batch.alter_column(
            "reviewed_at",
            new_column_name="reviewer_at",
            existing_type=sa.DateTime(timezone=True),
        )
        batch.add_column(sa.Column("reviewed_by", sa.Integer(), nullable=True))

    with op.batch_alter_table("apex_domains") as batch:
        batch.drop_constraint("uq_apex_domain_host", type_="unique")
        batch.create_unique_constraint("uq_apex_domain_workspace_host", ["workspace_id", "apex_hostname"])

    with op.batch_alter_table("full_domains") as batch:
        batch.drop_constraint("uq_full_domain_parts", type_="unique")
        batch.create_unique_constraint("uq_full_domain_workspace_parts", ["workspace_id", "apex_domain_id", "subdomain"])

    op.create_index("ix_urls_workspace_domain", "urls", ["workspace_id", "full_domain_id"])
    op.create_index(
        "ix_script_routes_workspace_domain_status",
        "script_routes",
        ["workspace_id", "apex_domain", "status"],
    )
    op.create_index("ix_script_routes_workspace_id", "script_routes", ["workspace_id"])

    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("username", sa.String(length=100), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False, server_default="active"),
        sa.Column("level", sa.Enum("viewer", "operator", "analyst", "manager", "admin", name="user_level"), nullable=False, server_default="viewer"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_username", "users", ["username"], unique=True)

    op.create_table(
        "workspaces",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False, server_default="active"),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_workspaces_name", "workspaces", ["name"], unique=True)

    op.create_table(
        "workspace_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.Enum("owner", "editor", "viewer", name="workspace_role"), nullable=False, server_default="viewer"),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),
    )

    op.create_table(
        "plan_limits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("user_level", sa.Enum("viewer", "operator", "analyst", "manager", "admin", name="plan_limit_user_level"), nullable=False),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_pages_per_job", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("max_storage_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_ai_calls_per_day", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("allow_session_reuse", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("allow_auto_activation", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "access_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("kind", sa.Enum("api", "plugin", name="token_kind"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_access_tokens_token_hash", "access_tokens", ["token_hash"], unique=True)

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=120), nullable=False),
        sa.Column("target_type", sa.String(length=120), nullable=True),
        sa.Column("target_id", sa.String(length=120), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
