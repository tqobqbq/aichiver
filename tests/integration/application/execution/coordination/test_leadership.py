from __future__ import annotations

import pytest

from sqlalchemy import text

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadershipUnavailable,
    PostgresCoordinatorLeadership,
)


def test_postgres_allows_only_one_frontier_periodic_coordinator(
    postgres_session_factory,
) -> None:
    first = PostgresCoordinatorLeadership.acquire(postgres_session_factory)
    backend_pid = first._backend_pid
    try:
        with postgres_session_factory() as probe:
            assert (
                probe.scalar(
                    text(
                        "SELECT state FROM pg_catalog.pg_stat_activity"
                        " WHERE pid = :backend_pid"
                    ),
                    {"backend_pid": backend_pid},
                )
                == "idle"
            )
        with pytest.raises(CoordinatorLeadershipUnavailable, match="another"):
            PostgresCoordinatorLeadership.acquire(postgres_session_factory)
        first.assert_held()
        assert first._backend_pid == backend_pid
    finally:
        first.close()

    with postgres_session_factory() as probe:
        assert (
            probe.scalar(
                text(
                    "SELECT state FROM pg_catalog.pg_stat_activity"
                    " WHERE pid = :backend_pid"
                ),
                {"backend_pid": backend_pid},
            )
            is None
        )
    replacement = PostgresCoordinatorLeadership.acquire(postgres_session_factory)
    replacement.close()
