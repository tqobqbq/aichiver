"""PostgreSQL leadership for the resident frontier/periodic coordinator."""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

_LOCK = {"class_id": 1_463_897_539, "object_id": 1}
# Coordinator writes rely on the lock; re-proving it at most once per second
# bounds a lost-leadership window without a query per scheduling step.
_CHECK_INTERVAL_SECONDS = 1.0


class CoordinatorLeadershipUnavailable(RuntimeError):
    """The process cannot prove that it owns coordinator leadership."""


class CoordinatorLeadership:
    """Own one session advisory lock on a dedicated connection."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._lock = Lock()
        self._checked = time.monotonic()
        # DBAPI autocommit keeps this connection checked out without an idle transaction.
        self._connection = session.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        if self._connection.scalar(text("SELECT pg_try_advisory_lock(:class_id, :object_id)"), _LOCK) is not True:
            session.close()
            raise CoordinatorLeadershipUnavailable(
                "another frontier/periodic coordinator holds PostgreSQL leadership"
            )

    @classmethod
    def acquire(cls, session_factory: Callable[[], Session]) -> CoordinatorLeadership:
        return cls(session_factory())

    def assert_held(self) -> None:
        with self._lock:
            if self._session is None:
                raise CoordinatorLeadershipUnavailable("coordinator leadership is closed")
            if time.monotonic() - self._checked < _CHECK_INTERVAL_SECONDS:
                return
            try:
                held = self._connection.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory'"
                        " AND pid = pg_backend_pid() AND classid = :class_id AND objid = :object_id"
                        " AND objsubid = 2 AND granted)"
                    ),
                    _LOCK,
                )
            except Exception as exc:
                self._close()
                raise CoordinatorLeadershipUnavailable("coordinator leadership could not be verified") from exc
            if not held:
                self._close()
                raise CoordinatorLeadershipUnavailable("coordinator leadership was lost")
            self._checked = time.monotonic()

    def close(self) -> None:
        with self._lock:
            if self._session is not None:
                try:
                    self._connection.scalar(text("SELECT pg_advisory_unlock(:class_id, :object_id)"), _LOCK)
                finally:
                    self._close()

    def _close(self) -> None:
        session, self._session = self._session, None
        session.close()

    def __enter__(self) -> CoordinatorLeadership:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


__all__ = ["CoordinatorLeadership", "CoordinatorLeadershipUnavailable"]
