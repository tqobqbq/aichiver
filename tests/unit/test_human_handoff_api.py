from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.capture.escalation import handoff
from webarchiver.capture.escalation.session import ApexSessionStore
from webarchiver.db.models import ApexDomain, PendingHumanChallenge, TopicFrontierState, Url
from webarchiver.db.session import Base
from webarchiver.storage.shared import get_or_create_url


def _db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def test_park_is_idempotent_per_url() -> None:
    db, engine = _db()
    try:
        a = handoff.park_challenge(db, url="https://example.com/x", apex_domain_id=1, challenge_kind="turnstile")
        b = handoff.park_challenge(db, url="https://example.com/x", apex_domain_id=1, challenge_kind="turnstile")
        assert a.id == b.id
        assert db.query(PendingHumanChallenge).count() == 1
    finally:
        db.close(); engine.dispose()


def test_claim_next_oldest_first_and_sets_token() -> None:
    db, engine = _db()
    try:
        handoff.park_challenge(db, url="https://example.com/a", apex_domain_id=1, challenge_kind="cloudflare")
        handoff.park_challenge(db, url="https://example.com/b", apex_domain_id=1, challenge_kind="recaptcha")
        claimed = handoff.claim_next(db, ttl_seconds=900)
        assert claimed.challenge_kind == "cloudflare"
        assert claimed.status == "claimed" and claimed.claim_token
        # second claim takes the next one
        assert handoff.claim_next(db, ttl_seconds=900).challenge_kind == "recaptcha"
        # nothing left
        assert handoff.claim_next(db, ttl_seconds=900) is None
    finally:
        db.close(); engine.dispose()


def test_expired_claim_is_reclaimable() -> None:
    db, engine = _db()
    try:
        handoff.park_challenge(db, url="https://example.com/a", apex_domain_id=1, challenge_kind="cloudflare")
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        handoff.claim_next(db, ttl_seconds=60, now=t0)
        # before expiry: nothing reclaimable
        assert handoff.claim_next(db, ttl_seconds=60, now=t0 + timedelta(seconds=30)) is None
        # after expiry: reclaimable
        assert handoff.claim_next(db, ttl_seconds=60, now=t0 + timedelta(seconds=120)) is not None
    finally:
        db.close(); engine.dispose()


def test_submit_solution_merges_cookies_and_requeues_frontier() -> None:
    db, engine = _db()
    try:
        url_row = get_or_create_url(db, "https://example.com/secret")
        db.add(TopicFrontierState(url_id=url_row.id, crawl_status="pending_human", discovery_depth=0))
        db.flush()
        challenge = handoff.park_challenge(db, url="https://example.com/secret", apex_domain_id=1, challenge_kind="login")
        claimed = handoff.claim_next(db, ttl_seconds=900)

        result = handoff.submit_solution(
            db,
            challenge_id=challenge.id,
            claim_token=claimed.claim_token,
            cookies=[{"name": "session", "value": "ok", "domain": "example.com", "path": "/"}],
        )
        assert result["status"] == "solved" and result["resumed"] is True
        assert db.query(PendingHumanChallenge).one().status == "solved"
        audit = db.query(PendingHumanChallenge).one().detail_json["handoff_audit"]
        assert [event["event"] for event in audit] == ["parked", "claimed", "submit_cookies"]
        assert audit[-1]["cookie_count"] == 1
        assert "session" not in str(audit)
        assert db.query(TopicFrontierState).one().crawl_status == "retry"
        state = ApexSessionStore(db).load(1)
        assert state.auth_state == "logged_in"
        assert {c["name"] for c in state.cookies["cookies"]} == {"session"}
    finally:
        db.close(); engine.dispose()


def test_submit_solution_rejects_bad_token() -> None:
    db, engine = _db()
    try:
        challenge = handoff.park_challenge(db, url="https://example.com/x", apex_domain_id=1, challenge_kind="cloudflare")
        handoff.claim_next(db, ttl_seconds=900)
        result = handoff.submit_solution(db, challenge_id=challenge.id, claim_token="wrong", cookies=[])
        assert result["status"] == "invalid_token"
        assert db.query(PendingHumanChallenge).one().status == "claimed"
        assert db.query(PendingHumanChallenge).one().detail_json["handoff_audit"][-1]["event"] == "invalid_token"
    finally:
        db.close(); engine.dispose()


def test_submit_solution_rejects_expired_claim_token() -> None:
    db, engine = _db()
    try:
        challenge = handoff.park_challenge(db, url="https://example.com/x", apex_domain_id=1, challenge_kind="cloudflare")
        t0 = datetime(2026, 1, 1, tzinfo=UTC)
        claimed = handoff.claim_next(db, ttl_seconds=60, now=t0)
        result = handoff.submit_solution(
            db,
            challenge_id=challenge.id,
            claim_token=claimed.claim_token,
            cookies=[],
            now=t0 + timedelta(seconds=120),
        )
        assert result["status"] == "expired_token"
        assert db.query(PendingHumanChallenge).one().status == "claimed"
        assert db.query(PendingHumanChallenge).one().detail_json["handoff_audit"][-1]["event"] == "expired_token"
    finally:
        db.close(); engine.dispose()


def test_submit_solution_pins_user_agent() -> None:
    db, engine = _db()
    try:
        challenge = handoff.park_challenge(db, url="https://example.com/x", apex_domain_id=3, challenge_kind="cloudflare")
        claimed = handoff.claim_next(db, ttl_seconds=900)
        handoff.submit_solution(
            db,
            challenge_id=challenge.id,
            claim_token=claimed.claim_token,
            cookies=[{"name": "cf", "value": "1", "domain": "example.com", "path": "/"}],
            user_agent="Mozilla/5.0 (Test) Solver",
        )
        assert ApexSessionStore(db).load(3).user_agent == "Mozilla/5.0 (Test) Solver"
    finally:
        db.close(); engine.dispose()


# --- API layer (TestClient) ---------------------------------------------------


def _client(monkeypatch, *, token="secret-token"):
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool

    from webarchiver.api import deps
    from webarchiver.api.app import create_app
    from webarchiver.settings import Settings

    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionMaker = sessionmaker(bind=engine, future=True)
    db = SessionMaker()

    settings = Settings(human_handoff_token=token)
    monkeypatch.setattr("webarchiver.api.routes_human_handoff.get_settings", lambda: settings)
    app = create_app()

    def _override_db():
        yield db

    app.dependency_overrides[deps.db_session] = _override_db
    return TestClient(app), db, engine


def test_api_requires_token(monkeypatch) -> None:
    client, db, engine = _client(monkeypatch)
    try:
        response = client.get("/api/handoff/next")
        assert response.status_code == 403
        assert response.json()["detail"] == {
            "status": "error",
            "error_kind": "auth_error",
            "reason": "invalid_handoff_token",
            "next_action": "submit_valid_token",
        }
        assert client.get("/api/handoff/next", headers={"Authorization": "Bearer wrong"}).status_code == 403
    finally:
        db.close(); engine.dispose()


def test_api_next_returns_204_when_empty_then_claims(monkeypatch) -> None:
    client, db, engine = _client(monkeypatch)
    try:
        auth = {"Authorization": "Bearer secret-token"}
        assert client.get("/api/handoff/next", headers=auth).status_code == 204
        handoff.park_challenge(db, url="https://example.com/a", apex_domain_id=1, challenge_kind="turnstile")
        db.commit()
        body = client.get("/api/handoff/next", headers=auth).json()
        assert body["challenge_kind"] == "turnstile"
        assert body["url"] == "https://example.com/a"
        assert body["claim_token"]
    finally:
        db.close(); engine.dispose()


def test_api_submit_cookies_resumes(monkeypatch) -> None:
    client, db, engine = _client(monkeypatch)
    try:
        auth = {"Authorization": "Bearer secret-token"}
        url_row = get_or_create_url(db, "https://example.com/a")
        db.add(TopicFrontierState(url_id=url_row.id, crawl_status="pending_human", discovery_depth=0))
        handoff.park_challenge(db, url="https://example.com/a", apex_domain_id=1, challenge_kind="cloudflare")
        db.commit()
        claimed = client.get("/api/handoff/next", headers=auth).json()
        response = client.post(
            f"/api/handoff/{claimed['challenge_id']}/cookies",
            headers=auth,
            json={"claim_token": claimed["claim_token"], "cookies": [{"name": "cf", "value": "1", "domain": "example.com", "path": "/"}]},
        )
        assert response.status_code == 200
        assert response.json()["resumed"] is True
        assert db.query(TopicFrontierState).one().crawl_status == "retry"
    finally:
        db.close(); engine.dispose()


def test_api_submit_cookies_rejects_invalid_payload_with_structured_detail(monkeypatch) -> None:
    client, db, engine = _client(monkeypatch)
    try:
        auth = {"Authorization": "Bearer secret-token"}
        response = client.post(
            "/api/handoff/999/cookies",
            headers=auth,
            json={"claim_token": "x", "cookies": "not-a-list"},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == {
            "status": "error",
            "error_kind": "validation_error",
            "reason": "invalid_cookies_payload",
            "next_action": "fix_request",
        }
    finally:
        db.close(); engine.dispose()
