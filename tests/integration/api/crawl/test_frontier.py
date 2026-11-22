from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import sessionmaker

from aichiver.api.crawl.frontier import router
from aichiver.crawl.frontier.runner import FrontierRunner
from aichiver.db.models import ApexDomain, FullDomain, GetUrl, GetUrlState, SiteAiPackage
from aichiver.url_identity import path_digest
from tests.helpers.crawl import HeldLeadership


@pytest.mark.parametrize("beyond_fixed_tail", [False, True])
def test_retry_wakes_only_its_url_after_the_sweep_has_finished(
    postgres_database_engine, beyond_fixed_tail: bool,
) -> None:
    sessions = sessionmaker(postgres_database_engine, expire_on_commit=False)
    observed = datetime(2026, 9, 19, tzinfo=UTC)

    def add_url(db, identifier, domain_id):
        path = f"/work/{identifier}"
        db.add(GetUrl(
            id=identifier, full_domain_id=domain_id, is_https=True,
            path=path, path_digest=path_digest(path),
        ))
        db.flush()
        db.add(GetUrlState(
            url_id=identifier, suppression_reason="operator-suppressed",
            processing_consecutive_failures=2, last_processing_attempted_at=observed,
            last_fetch_attempted_at=observed, last_fetch_success_at=observed,
            last_http_status=200, score=17,
        ))

    with sessions() as db:
        db.add(SiteAiPackage(id=0))
        db.flush()
        apex = ApexDomain(
            apex_hostname="retry.example", site_ai_package_id=0,
        )
        db.add(apex)
        db.flush()
        domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        db.add(domain)
        db.flush()
        domain_id = domain.id
        add_url(db, 7, domain_id)
        db.commit()

    runner = FrontierRunner(
        package_runtime=SimpleNamespace(), session_factory=sessions,
        leadership=HeldLeadership(),
        min_sweep_interval_seconds=3600,
    )
    with sessions() as db:
        assert runner.reserve_next(db) is None
    before = runner.status()
    assert before["fixed_tail"] == before["durable_cursor"] == 7
    with sessions() as db:
        add_url(db, 8, domain_id)
        db.commit()
    target = 8 if beyond_fixed_tail else 7
    untouched = 7 if beyond_fixed_tail else 8
    app = FastAPI()
    app.state.resources = SimpleNamespace(
        session_factory=sessions, frontier_runner=runner,
    )
    app.include_router(router)

    with TestClient(app) as client:
        first = client.post(f"/api/frontier/{target}/retry")
        repeated = client.post(f"/api/frontier/{target}/retry")

    assert first.status_code == repeated.status_code == 200
    assert first.json() == {"url_id": target, "queued": True}
    assert repeated.json() == {"url_id": target, "queued": True}  # still at the front
    after = runner.status()
    assert after["new_lane"]["queue_size"] == 1
    for key in ("sweep_started_at", "fixed_tail", "durable_cursor"):
        assert after[key] == before[key]
    with sessions() as db:
        retried = db.get(GetUrlState, target)
        assert retried.last_processing_attempted_at is None
        assert retried.suppression_reason is None
        assert retried.processing_consecutive_failures == 0
        assert retried.last_fetch_attempted_at == observed
        assert retried.last_fetch_success_at == observed
        assert retried.last_http_status == 200
        assert retried.score == 17
        assert db.get(GetUrlState, untouched).suppression_reason == "operator-suppressed"
        selection = runner.reserve_next(db)
        assert selection is not None and selection.url_id == target
        assert runner.reserve_next(db) is None
