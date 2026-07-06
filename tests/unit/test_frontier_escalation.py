from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application import frontier_run_state
from webarchiver.application.frontier_projection_policy import OVERRIDE_URL_STATES
from webarchiver.application.frontier_types import escalation_outcome
from webarchiver.candidate_discovery.pending import PENDING_TRAINING_FEATURES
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
        db.flush()
        PENDING_TRAINING_FEATURES.put(url_row.id, apex_domain_id=1, x=(7,))

        item = SimpleNamespace(url=url_row)
        frontier_run_state.record_parked(
            db,
            item=item,
            payload={"status": "pending_human"},
            status="pending_human",
            now=datetime(2026, 1, 1, tzinfo=UTC),
        )

        # "pending_human" is an override state — never re-selected by the frontier.
        assert url_row.state == "pending_human"
        assert "pending_human" in OVERRIDE_URL_STATES
        assert url_row.last_attempted_at is not None
        # parked urls never train; their pending feature is discarded
        assert PENDING_TRAINING_FEATURES.pop(url_row.id) is None
    finally:
        db.close()
        engine.dispose()
