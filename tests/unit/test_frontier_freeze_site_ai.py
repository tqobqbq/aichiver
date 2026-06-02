from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.frontier import FrontierRunner
from webarchiver.db.models import ApexDomain, FullDomain, TopicFrontierState, Url
from webarchiver.db.session import Base


def test_paused_apex_is_excluded_from_project_frontier_and_run_next() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        apex, state = _insert_frontier_url(db, status="paused")
        runner = FrontierRunner(script_execution=MagicMock())
        runner.clear_runtime_frontier_queue()

        assert runner.project_frontier(db, limit=10, include_suppressed=False) == []
        assert runner.run_next(db) is None

        apex.status = "active"
        state.crawl_status = "queued"
        db.commit()
        runner.clear_runtime_frontier_queue()

        projected = runner.project_frontier(db, limit=10, include_suppressed=False)
        assert [item.url.original_url for item in projected] == ["https://example.com/article"]
    finally:
        db.close()
        engine.dispose()


def _insert_frontier_url(db, *, status: str) -> tuple[ApexDomain, TopicFrontierState]:
    apex = ApexDomain(apex_hostname="example.com", status=status, route_script_id=0)
    db.add(apex)
    db.flush()
    full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(full_domain)
    db.flush()
    url = Url(
        full_domain_id=full_domain.id,
        scheme_code=2,
        method_code=1,
        path="/article",
        original_url="https://example.com/article",
        consecutive_failures=0,
    )
    db.add(url)
    db.flush()
    state = TopicFrontierState(
        url_id=url.id,
        discovered_at=datetime(2026, 6, 2, tzinfo=UTC),
        crawl_status="queued",
        priority_score=80,
        topic_score=90,
        uncertainty_score=10,
        score_breakdown_json={"topic": 90},
    )
    db.add(state)
    db.commit()
    return apex, state
