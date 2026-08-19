"""PostgreSQL leadership for the resident frontier/periodic coordinator."""

from __future__ import annotations

from collections.abc import Callable
from threading import RLock
from typing import Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.orm import Session

_LEADERSHIP_LOCK_CLASS = 1_463_897_539
_LEADERSHIP_LOCK_OBJECT = 1


class CoordinatorLeadershipUnavailable(RuntimeError):
    """The process cannot prove that it owns coordinator leadership."""


@runtime_checkable
class CoordinatorLeadership(Protocol):
    def assert_held(self) -> None: ...

    def close(self) -> None: ...


class PostgresCoordinatorLeadership:
    """Own one session advisory lock on a dedicated serialized Session."""

    def __init__(self, session: Session) -> None:
        if not isinstance(session, Session):
            raise TypeError("leadership requires a SQLAlchemy Session")
        self._session = session
        self._lock = RLock()
        self._closed = False
        try:
            if session.in_transaction():
                raise ValueError("leadership requires a fresh SQLAlchemy Session")
            # Keep this Connection checked out until close(). DBAPI autocommit
            # avoids an idle transaction without returning a NullPool
            # connection and thereby dropping the session advisory lock.
            self._connection = session.connection(
                execution_options={"isolation_level": "AUTOCOMMIT"}
            )
            backend_pid = self._connection.scalar(text("SELECT pg_backend_pid()"))
            acquired = self._connection.scalar(
                text("SELECT pg_try_advisory_lock(:class_id, :object_id)"),
                _lock_parameters(),
            )
        except BaseException as failure:
            self._closed = True
            try:
                session.close()
            except BaseException as close_failure:
                raise BaseExceptionGroup(
                    "coordinator leadership acquisition and cleanup both failed",
                    [failure, close_failure],
                ) from None
            if not isinstance(failure, Exception):
                raise
            raise CoordinatorLeadershipUnavailable(
                "PostgreSQL coordinator leadership could not be acquired"
            ) from failure
        if isinstance(backend_pid, bool) or not isinstance(backend_pid, int):
            self._closed = True
            session.close()
            raise CoordinatorLeadershipUnavailable(
                "PostgreSQL returned an invalid coordinator backend PID"
            )
        self._backend_pid = backend_pid
        if acquired is not True:
            self._closed = True
            session.close()
            raise CoordinatorLeadershipUnavailable(
                "another frontier/periodic coordinator holds PostgreSQL leadership"
            )

    @classmethod
    def acquire(
        cls,
        session_factory: Callable[[], Session],
    ) -> PostgresCoordinatorLeadership:
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        return cls(session_factory())

    def assert_held(self) -> None:
        with self._lock:
            if self._closed:
                raise CoordinatorLeadershipUnavailable(
                    "coordinator leadership is closed"
                )
            try:
                held = self._connection.scalar(
                    text(
                        "SELECT pg_backend_pid() = :backend_pid AND EXISTS ("
                        "SELECT 1 FROM pg_catalog.pg_locks"
                        " WHERE locktype = 'advisory'"
                        " AND pid = :backend_pid"
                        " AND classid = :class_id"
                        " AND objid = :object_id"
                        " AND objsubid = 2"
                        " AND granted)"
                    ),
                    {
                        **_lock_parameters(),
                        "backend_pid": self._backend_pid,
                    },
                )
            except BaseException as failure:
                self._closed = True
                try:
                    self._session.close()
                except BaseException as close_failure:
                    failure.add_note(
                        "leadership Session cleanup also failed: "
                        f"{type(close_failure).__name__}"
                    )
                if not isinstance(failure, Exception):
                    raise
                raise CoordinatorLeadershipUnavailable(
                    "coordinator leadership could not be verified"
                ) from failure
            if held is not True:
                self._closed = True
                self._session.close()
                raise CoordinatorLeadershipUnavailable(
                    "coordinator leadership was lost"
                )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            failure: BaseException | None = None
            try:
                released = self._connection.scalar(
                    text(
                        "SELECT CASE WHEN pg_backend_pid() = :backend_pid"
                        " THEN pg_advisory_unlock(:class_id, :object_id)"
                        " ELSE FALSE END"
                    ),
                    {
                        **_lock_parameters(),
                        "backend_pid": self._backend_pid,
                    },
                )
                if released is not True:
                    failure = CoordinatorLeadershipUnavailable(
                        "PostgreSQL did not confirm coordinator leadership release"
                    )
            except BaseException as exc:
                failure = exc
            finally:
                try:
                    self._session.close()
                except BaseException as close_failure:
                    if failure is None:
                        failure = close_failure
                    else:
                        failure.add_note(
                            "leadership Session close also failed: " f"{close_failure}"
                        )
            if failure is not None:
                raise failure

    def __enter__(self) -> PostgresCoordinatorLeadership:
        self.assert_held()
        return self

    def __exit__(self, *exc_info: object) -> None:
        del exc_info
        self.close()


def _lock_parameters() -> dict[str, int]:
    return {
        "class_id": _LEADERSHIP_LOCK_CLASS,
        "object_id": _LEADERSHIP_LOCK_OBJECT,
    }


__all__ = [
    "CoordinatorLeadership",
    "CoordinatorLeadershipUnavailable",
    "PostgresCoordinatorLeadership",
]
