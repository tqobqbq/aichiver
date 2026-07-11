from __future__ import annotations

from unittest.mock import MagicMock

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.frontier import FrontierRunner
from webarchiver.db.models import ApexDomain, FullDomain, GetUrl
from webarchiver.db.session import Base


def test_paused_apex_is_excluded_from_sweep_selection() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    db = Session()
    try:
        apex = _insert_frontier_url(db, status="paused")
        runner = FrontierRunner(script_execution=MagicMock())
        runner.clear_runtime_frontier_queue()

        assert runner.run_next(db) is None

        apex.status = "active"
        db.commit()
        runner.clear_runtime_frontier_queue()

        selected = runner.sweep.next_url(db)
        assert selected is not None
        assert selected.url == "https://example.com/article"
    finally:
        db.close()
        engine.dispose()


def _insert_frontier_url(db, *, status: str) -> ApexDomain:
    apex = ApexDomain(apex_hostname="example.com", status=status, route_script_id=0)
    db.add(apex)
    db.flush()
    full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(full_domain)
    db.flush()
    url = GetUrl(
        full_domain_id=full_domain.id,
        scheme_code=2,
        path="/article",
        original_url="https://example.com/article",
        consecutive_failures=0,
        score=80,
        topic_score=90,
        uncertainty=10,
    )
    db.add(url)
    db.commit()
    return apex
