from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application import frontier_run_state
from webarchiver.application.frontier_types import escalation_outcome
from webarchiver.db.models import FrontierAttempt, TopicFrontierState
from webarchiver.db.session import Base
from webarchiver.storage.shared import get_or_create_url


def _db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def test_escalation_outcome_reads_capture_payload() -> None:
    assert escalation_outcome({"escalation": {"outcome": "pending_human"}}) == "pending_human"
    assert escalation_outcome({"escalation": {"outcome": "blocked"}}) == "blocked"
    assert escalation_outcome({"capture_id": 1}) is None
    assert escalation_outcome(None) is None


def test_record_parked_holds_url_out_of_selectable_frontier() -> None:
    db, engine = _db()
    try:
        url_row = get_or_create_url(db, "https://example.com/secret")
        state = TopicFrontierState(url_id=url_row.id, crawl_status="queued", discovery_depth=0)
        attempt = FrontierAttempt(url_id=url_row.id, status="selected", started_at=datetime(2026, 1, 1, tzinfo=UTC))
        db.add_all([state, attempt])
        db.flush()

        item = SimpleNamespace(url=url_row)
        frontier_run_state.record_parked(db, item=item, frontier_state=state, attempt=attempt, payload={"status": "pending_human"}, status="pending_human", now=datetime(2026, 1, 1, tzinfo=UTC))

        # "pending_human" is not in the selectable set (queued/retry/revisit).
        assert state.crawl_status == "pending_human"
        assert attempt.status == "pending_human"
        assert url_row.last_attempted_at is not None
    finally:
        db.close(); engine.dispose()
