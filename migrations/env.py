from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from aichiver.db.models import Base
from aichiver.db.roles import (
    quoted_database_role,
    set_sqlalchemy_owner_role,
)
from aichiver.infra.database_maintenance import (
    MIGRATION_BOOTSTRAP_LOCK_ID,
    acquire_migration_transaction_lock,
)
from aichiver.config import get_settings

config = context.config
settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.execute(
            f"SET ROLE {quoted_database_role(settings.database_owner_role)}"
        )
        context.execute(
            "SELECT pg_advisory_xact_lock("
            f"{MIGRATION_BOOTSTRAP_LOCK_ID[0]}, {MIGRATION_BOOTSTRAP_LOCK_ID[1]})"
        )
        context.run_migrations()


def run_migrations_online() -> None:
    supplied_connection = config.attributes.get("connection")
    if supplied_connection is not None:
        _run_migrations(supplied_connection)
        return

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        _run_migrations(connection)


def _run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        # SET ROLE executes SQL, so it must be inside the transaction Alembic
        # owns; otherwise SQLAlchemy can leave the migration in an outer tx.
        set_sqlalchemy_owner_role(connection, settings.database_owner_role)
        acquire_migration_transaction_lock(connection)
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
