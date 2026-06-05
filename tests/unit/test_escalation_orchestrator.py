from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator
from webarchiver.capture.escalation.session import ApexSessionStore
from webarchiver.db.models import ApexDomain, PendingHumanChallenge
from webarchiver.db.session import Base
from webarchiver.settings import Settings
from webarchiver.storage.shared import get_or_create_apex_domain


def _db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def _result(*, status=200, html="<html><body>" + "x" * 600 + "</body></html>", headers=None, content_type="text/html"):
    return CaptureResult(
        request_url="https://example.com/",
        final_url="https://example.com/",
        status_code=status,
        content_type=content_type,
        html=html,
        text_content=html,
        raw_bytes=html.encode("utf-8"),
        metadata={"headers": headers or {"content-type": content_type}},
    )


def _apex_id(db):
    apex = get_or_create_apex_domain(db, "https://example.com/")
    db.flush()
    return apex.id


def test_passthrough_when_disabled() -> None:
    calls = []
    orch = CaptureOrchestrator(settings=Settings(escalation_enabled=False))
    out = orch.capture("https://example.com/", requests_transport=lambda u: calls.append(u) or _result(), db="not-a-session")
    assert calls == ["https://example.com/"]
    assert out.status_code == 200


def test_passthrough_when_db_is_not_a_session() -> None:
    orch = CaptureOrchestrator(settings=Settings())
    out = orch.capture("https://example.com/", requests_transport=lambda u: _result(html="raw"), db=object())
    assert out.html == "raw"


def test_clean_requests_capture_is_returned_and_learns_nothing_bad() -> None:
    db, engine = _db()
    try:
        _apex_id(db)
        orch = CaptureOrchestrator(settings=Settings())
        out = orch.capture("https://example.com/", requests_transport=lambda u: _result(), db=db)
        assert out.status_code == 200
        assert "escalation" not in out.metadata
        state = ApexSessionStore(db).load(_apex_id(db))
        assert state.tier_floor == "requests"
        # A pristine session writes no row (no write amplification at scale).
        from webarchiver.db.models import ApexSession

        assert db.query(ApexSession).count() == 0
    finally:
        db.close(); engine.dispose()


def test_empty_shell_escalates_to_browser_and_pins_tier_floor() -> None:
    db, engine = _db()
    try:
        browser_calls = []

        def browser(url):
            browser_calls.append(url)
            return _result(html="<html><body>" + "rendered " * 100 + "</body></html>")

        orch = CaptureOrchestrator(settings=Settings(), browser_transport=browser)
        out = orch.capture("https://example.com/", requests_transport=lambda u: _result(html='<div id="root"></div>'), db=db)
        assert browser_calls == ["https://example.com/"]
        assert "rendered" in out.html
        assert ApexSessionStore(db).load(_apex_id(db)).tier_floor == "browser"
    finally:
        db.close(); engine.dispose()


def test_unsolvable_cloudflare_parks_for_human() -> None:
    db, engine = _db()
    try:
        cf = _result(status=503, html="<title>Just a moment...</title><div id='challenge-platform'></div>",
                     headers={"server": "cloudflare", "content-type": "text/html"})
        orch = CaptureOrchestrator(settings=Settings(), browser_transport=lambda u: cf)
        out = orch.capture("https://example.com/", requests_transport=lambda u: cf, db=db)
        assert out.metadata["escalation"]["outcome"] == "pending_human"
        assert out.metadata["escalation"]["challenge_kind"] == "cloudflare"
        parked = db.query(PendingHumanChallenge).one()
        assert parked.status == "pending" and parked.challenge_kind == "cloudflare"
    finally:
        db.close(); engine.dispose()


def test_recaptcha_without_solver_parks_for_human() -> None:
    db, engine = _db()
    try:
        page = _result(html='<form><div class="g-recaptcha" data-sitekey="k"></div></form>')
        orch = CaptureOrchestrator(settings=Settings(), browser_transport=lambda u: page)
        out = orch.capture("https://example.com/", requests_transport=lambda u: page, db=db)
        assert out.metadata["escalation"]["challenge_kind"] == "recaptcha"
        assert db.query(PendingHumanChallenge).one().challenge_kind == "recaptcha"
    finally:
        db.close(); engine.dispose()


def test_challenge_blocks_without_parking_when_handoff_disabled() -> None:
    db, engine = _db()
    try:
        cf = _result(status=503, html="just a moment", headers={"server": "cloudflare", "content-type": "text/html"})
        orch = CaptureOrchestrator(settings=Settings(human_handoff_enabled=False), browser_transport=lambda u: cf)
        out = orch.capture("https://example.com/", requests_transport=lambda u: cf, db=db)
        assert out.metadata["escalation"]["outcome"] == "blocked"
        assert db.query(PendingHumanChallenge).count() == 0
    finally:
        db.close(); engine.dispose()


def test_cookies_from_requests_persist_to_apex_session() -> None:
    db, engine = _db()
    try:
        result = _result()
        result.metadata["cookies"] = [{"name": "sid", "value": "v", "domain": "example.com", "path": "/"}]
        orch = CaptureOrchestrator(settings=Settings())
        orch.capture("https://example.com/", requests_transport=lambda u: result, db=db)
        state = ApexSessionStore(db).load(_apex_id(db))
        assert state.has_cookies()
        assert {c["name"] for c in state.cookies["cookies"]} == {"sid"}
    finally:
        db.close(); engine.dispose()


def test_fetch_delegates_through_baseline_script(monkeypatch) -> None:
    from scripts.system.baseline_script_base import BaselineCrawlerScript

    captured = {}

    class FakeOrchestrator:
        def capture(self, url, *, requests_transport, db=None):
            captured["url"] = url
            captured["db"] = db
            return _result(html="delegated")

    monkeypatch.setattr("webarchiver.capture.escalation.CaptureOrchestrator", FakeOrchestrator)
    out = BaselineCrawlerScript.__new__(BaselineCrawlerScript).fetch("https://example.com/", db="sentinel")
    assert out.html == "delegated"
    assert captured == {"url": "https://example.com/", "db": "sentinel"}
