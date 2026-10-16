import pytest
import sqlalchemy as sa

from aichiver.db.session import build_session_factory
from aichiver.infra.database_maintenance import (
    MIGRATION_BOOTSTRAP_LOCK_ID,
    acquire_migration_transaction_lock,
    migration_bootstrap_lock,
)


def _try_lock(connection: sa.Connection) -> bool:
    return connection.scalar(
        sa.text("SELECT pg_try_advisory_xact_lock(:namespace, :identity)"),
        {
            "namespace": MIGRATION_BOOTSTRAP_LOCK_ID[0],
            "identity": MIGRATION_BOOTSTRAP_LOCK_ID[1],
        },
    )


def test_bootstrap_lock_serializes_maintenance_across_commits(
    postgres_engine: sa.Engine,
) -> None:
    with postgres_engine.connect() as owner, postgres_engine.connect() as contender:
        with migration_bootstrap_lock(owner):
            assert _try_lock(contender) is False
            contender.rollback()
            with owner.begin():
                acquire_migration_transaction_lock(owner)
                owner.execute(sa.text("SELECT 1"))
            assert _try_lock(contender) is False
            contender.rollback()
        assert _try_lock(contender) is True
        contender.rollback()


def test_migration_lock_is_released_when_the_transaction_rolls_back(
    postgres_engine: sa.Engine,
) -> None:
    with postgres_engine.connect() as owner, postgres_engine.connect() as contender:
        transaction = owner.begin()
        acquire_migration_transaction_lock(owner)
        assert _try_lock(contender) is False
        contender.rollback()
        transaction.rollback()
        assert _try_lock(contender) is True
        contender.rollback()


def test_failed_bootstrap_releases_lock_for_the_next_operator(
    postgres_engine: sa.Engine,
) -> None:
    with postgres_engine.connect() as owner, postgres_engine.connect() as contender:
        with pytest.raises(ValueError, match="bootstrap failed"):
            with migration_bootstrap_lock(owner):
                owner.execute(sa.text("SELECT 1"))
                raise ValueError("bootstrap failed")
        assert _try_lock(contender) is True
        contender.rollback()


def test_ordinary_session_has_no_global_gate_during_schema_maintenance(
    postgres_engine: sa.Engine,
) -> None:
    engine, factory = build_session_factory(
        postgres_engine.url.render_as_string(hide_password=False),
    )
    try:
        with postgres_engine.connect() as owner:
            with migration_bootstrap_lock(owner):
                with factory() as db:
                    db.execute(sa.text("SET LOCAL statement_timeout = '1s'"))
                    assert db.scalar(sa.text("SELECT 42")) == 42
                    db.commit()
    finally:
        engine.dispose()
