from __future__ import annotations

import pytest
from sqlalchemy import text

from aichiver.infra.postgres_locks import CoordinatorLeadership, CoordinatorLeadershipUnavailable

_HOLDER = text(
    "SELECT activity.state FROM pg_catalog.pg_locks AS locks"
    " JOIN pg_catalog.pg_stat_activity AS activity USING (pid)"
    " WHERE locks.locktype = 'advisory' AND locks.classid = 1463897539"
    " AND locks.objid = 1 AND locks.objsubid = 2 AND locks.granted"
    " AND locks.database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database())"
)


def test_postgres_allows_only_one_frontier_periodic_coordinator(postgres_session_factory) -> None:
    first = CoordinatorLeadership.acquire(postgres_session_factory)
    try:
        with postgres_session_factory() as probe:
            # The holder keeps no transaction open while it owns the lock.
            assert list(probe.scalars(_HOLDER)) == ["idle"]
        with pytest.raises(CoordinatorLeadershipUnavailable, match="another"):
            CoordinatorLeadership.acquire(postgres_session_factory)
        first.assert_held()
    finally:
        first.close()

    with postgres_session_factory() as probe:
        assert list(probe.scalars(_HOLDER)) == []
    CoordinatorLeadership.acquire(postgres_session_factory).close()
