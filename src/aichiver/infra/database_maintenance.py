"""Exclusive PostgreSQL coordination for migrations and project bootstrap."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.engine import Connection


# A dedicated two-int key keeps schema maintenance separate from application
# advisory locks, including the coordinator's leadership lock.
MIGRATION_BOOTSTRAP_LOCK_ID = (0x41494348, 0x5343484D)
_LOCK_PARAMETERS = {
    "namespace": MIGRATION_BOOTSTRAP_LOCK_ID[0],
    "identity": MIGRATION_BOOTSTRAP_LOCK_ID[1],
}


def acquire_migration_transaction_lock(connection: Connection) -> None:
    """Hold schema maintenance exclusivity until the current transaction ends."""

    connection.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :identity)"),
        _LOCK_PARAMETERS,
    )


@contextmanager
def migration_bootstrap_lock(connection: Connection) -> Iterator[Connection]:
    """Hold one connection's exclusive lock across bootstrap transactions.

    The caller supplies an idle connection and uses it for migrations inside
    the scope. Bootstrap may commit ordinary Sessions while this connection
    continues to own the lock. No application transaction acquires this lock.
    """

    if connection.in_transaction():
        raise RuntimeError("migration/bootstrap lock requires an idle connection")
    try:
        connection.execute(
            text("SELECT pg_advisory_lock(:namespace, :identity)"),
            _LOCK_PARAMETERS,
        )
        connection.commit()
    except BaseException:
        # A pooled connection must never retain a lock whose acquisition was
        # interrupted or whose acknowledgement was lost.
        connection.invalidate()
        raise
    failure: BaseException | None = None
    try:
        yield connection
    except BaseException as exc:
        failure = exc
        raise
    finally:
        try:
            if connection.in_transaction():
                connection.rollback()
            if connection.invalidated:
                raise ConnectionError("migration/bootstrap lock connection was lost")
            released = connection.scalar(
                text("SELECT pg_advisory_unlock(:namespace, :identity)"),
                _LOCK_PARAMETERS,
            )
            if released is not True:
                raise RuntimeError("migration/bootstrap lock was no longer held")
            connection.commit()
        except BaseException as cleanup_failure:
            connection.invalidate()
            if failure is None:
                raise
            failure.add_note(
                "migration/bootstrap lock cleanup also failed: "
                f"{type(cleanup_failure).__name__}"
            )
