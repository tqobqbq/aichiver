from __future__ import annotations

from collections.abc import Iterator, Mapping

import pytest

from sqlalchemy import Engine

from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlResult

from aichiver.application.execution.frontier.runner import FrontierRunner

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
)

from aichiver.site_ai.runtime.protocol.codec import encode_operation_result

from aichiver.url_identity import path_digest


class _Worker:
    def __init__(
        self,
        result: ProcessUrlResult | None = None,
        *,
        failure: Exception | None = None,
    ) -> None:
        self.result = result or ProcessUrlResult.completed()
        self.failure = failure
        self.envelopes: list[Mapping[str, object]] = []

    def execute(self, envelope: Mapping[str, object]) -> object:
        self.envelopes.append(envelope)
        if self.failure is not None:
            raise self.failure
        return encode_operation_result(self.result)


def _noop_rollover_fence(_session: Session) -> None:
    return None


@pytest.fixture()
def db(postgres_database_engine: Engine) -> Iterator[Session]:
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.commit()
        yield session


def _add_url(
    db: Session,
    *,
    apex_hostname: str,
    path: str,
) -> GetUrl:
    apex = ApexDomain(
        apex_hostname=apex_hostname,
        site_ai_package_id=0,
        site_ai_package_waiting=False,
    )
    db.add(apex)
    db.flush()
    domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(domain)
    db.flush()
    url = GetUrl(
        full_domain_id=domain.id,
        is_https=True,
        path=path,
        path_digest=path_digest(path),
    )
    db.add(url)
    db.flush()
    db.add(GetUrlState(url_id=url.id))
    db.commit()
    return url


def test_postgres_selection_is_url_id_ordered(db: Session) -> None:
    first = _add_url(db, apex_hostname="first.example", path="/one")
    second = _add_url(db, apex_hostname="second.example", path="/two")
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        batch_size=10,
        flush_every=100,
        min_sweep_interval_seconds=3_600,
    )

    selection_one = runner.reserve_next(db)
    selection_two = runner.reserve_next(db)

    assert selection_one is not None and selection_one.url_id == first.id
    assert selection_two is not None and selection_two.url_id == second.id
    assert selection_one.url_id < selection_two.url_id


def test_postgres_selection_excludes_inactive_package(db: Session) -> None:
    url = _add_url(db, apex_hostname="inactive.example", path="/one")
    package = db.get(SiteAiPackage, 0)
    assert package is not None
    package.is_active = False
    db.commit()
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        min_sweep_interval_seconds=3_600,
    )

    assert runner.reserve_next(db) is None
    assert url.id <= int(runner.runtime_frontier_queue_status()["safe_cursor"])
