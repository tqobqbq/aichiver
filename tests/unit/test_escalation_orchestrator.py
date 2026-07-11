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


def test_post_request_spec_is_preserved_through_requests_tier() -> None:
    from scripts.system.site_script_base import ScriptRequestSpec

    db, engine = _db()
    try:
        spec = ScriptRequestSpec(
            method="post",
            url="https://example.com/api",
            request_body=b"a=1",
            request_content_type="application/x-www-form-urlencoded",
            extra={"headers": {"X-Test": "yes"}},
        )
        seen = []
        orch = CaptureOrchestrator(settings=Settings())
        out = orch.capture(spec, requests_transport=lambda request: seen.append(request) or _result(), db=db)

        assert out.status_code == 200
        assert seen == [spec]
    finally:
        db.close()
        engine.dispose()


def test_post_request_spec_is_preserved_through_browser_tier() -> None:
    from scripts.system.site_script_base import ScriptRequestSpec

    db, engine = _db()
    try:
        spec = ScriptRequestSpec(
            method="post",
            url="https://example.com/api",
            request_body=b"a=1",
            request_content_type="application/x-www-form-urlencoded",
            retry_safe=True,
        )
        seen = []

        class Browser:
            def __call__(self, url):
                raise AssertionError(f"POST must not be downgraded to browser GET: {url}")

            def capture_request(self, request):
                seen.append(request)
                return _result(html="<html><body>" + "rendered " * 100 + "</body></html>")

        orch = CaptureOrchestrator(settings=Settings(), browser_transport=Browser())
        out = orch.capture(
            spec,
            requests_transport=lambda request: _result(html='<div id="root"></div>'),
            db=db,
        )

        assert out.status_code == 200
        assert seen == [spec]
    finally:
        db.close()
        engine.dispose()


def test_unsafe_post_never_replays_when_requests_result_needs_browser() -> None:
    from scripts.system.site_script_base import ScriptRequestSpec

    db, engine = _db()
    try:
        spec = ScriptRequestSpec(
            method="post",
            url="https://example.com/api",
            request_body=b"a=1",
            request_content_type="application/x-www-form-urlencoded",
        )
        request_calls = []
        browser_calls = []
        first = _result(html='<div id="root"></div>')
        orch = CaptureOrchestrator(
            settings=Settings(),
            browser_transport=lambda url: browser_calls.append(url) or _result(),
        )

        out = orch.capture(
            spec,
            requests_transport=lambda request: request_calls.append(request) or first,
            db=db,
        )

        assert out is first
        assert request_calls == [spec]
        assert browser_calls == []
        assert out.metadata["escalation"]["outcome"] == "blocked"
        assert out.metadata["escalation"]["replay_suppressed"] is True
    finally:
        db.close()
        engine.dispose()


def test_retry_safe_post_browser_escalation_fails_closed_without_request_transport() -> None:
    import pytest

    from scripts.system.site_script_base import ScriptRequestSpec

    db, engine = _db()
    try:
        spec = ScriptRequestSpec(
            method="post",
            url="https://example.com/api",
            request_body=b"a=1",
            request_content_type="application/x-www-form-urlencoded",
            retry_safe=True,
        )
        orch = CaptureOrchestrator(
            settings=Settings(),
            browser_transport=lambda url: _result(),
        )

        with pytest.raises(RuntimeError, match="does not support POST request specs"):
            orch.capture(
                spec,
                requests_transport=lambda request: _result(html='<div id="root"></div>'),
                db=db,
            )
    finally:
        db.close()
        engine.dispose()


def test_nonempty_idempotency_key_allows_post_escalation_case_insensitively() -> None:
    from scripts.system.site_script_base import ScriptRequestSpec

    db, engine = _db()
    try:
        spec = ScriptRequestSpec(
            method="post",
            url="https://example.com/api",
            request_body=b"{}",
            request_content_type="application/json",
            extra={"headers": {"iDeMpOtEnCy-KeY": " request-123 "}},
        )
        request_calls = []
        browser_calls = []

        class Browser:
            def __call__(self, url):
                raise AssertionError(f"POST must remain a POST request: {url}")

            def capture_request(self, request):
                browser_calls.append(request)
                return _result()

        out = CaptureOrchestrator(
            settings=Settings(),
            browser_transport=Browser(),
        ).capture(
            spec,
            requests_transport=lambda request: request_calls.append(request) or _result(html='<div id="root"></div>'),
            db=db,
        )

        assert out.status_code == 200
        assert request_calls == [spec]
        assert browser_calls == [spec]
    finally:
        db.close()
        engine.dispose()


def test_empty_idempotency_key_does_not_allow_post_replay() -> None:
    from scripts.system.site_script_base import ScriptRequestSpec

    db, engine = _db()
    try:
        spec = ScriptRequestSpec(
            method="post",
            url="https://example.com/api",
            extra={"headers": {"Idempotency-Key": "   "}},
        )
        calls = []
        out = CaptureOrchestrator(settings=Settings()).capture(
            spec,
            requests_transport=lambda request: calls.append(request) or _result(html='<div id="root"></div>'),
            db=db,
        )

        assert calls == [spec]
        assert out.metadata["escalation"]["replay_suppressed"] is True
    finally:
        db.close()
        engine.dispose()


def test_tier_floor_browser_executes_unsafe_post_only_once() -> None:
    from scripts.system.site_script_base import ScriptRequestSpec

    db, engine = _db()
    try:
        apex_id = _apex_id(db)
        store = ApexSessionStore(db)
        state = store.load(apex_id)
        state.tier_floor = "browser"
        store.save(state)
        db.commit()

        spec = ScriptRequestSpec(method="post", url="https://example.com/api")
        browser_calls = []

        class Browser:
            def capture_request(self, request):
                browser_calls.append(request)
                return _result()

        out = CaptureOrchestrator(
            settings=Settings(),
            browser_transport=Browser(),
        ).capture(
            spec,
            requests_transport=lambda request: (_ for _ in ()).throw(
                AssertionError("browser tier must not call requests transport")
            ),
            db=db,
        )

        assert out.status_code == 200
        assert browser_calls == [spec]
    finally:
        db.close()
        engine.dispose()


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


def test_proxy_failure_cools_down_and_fails_over() -> None:
    from webarchiver.db.models import ProxyEndpoint

    db, engine = _db()
    try:
        _apex_id(db)
        db.add_all([ProxyEndpoint(proxy_url="http://p1", weight=100), ProxyEndpoint(proxy_url="http://p2", weight=90)])
        db.flush()
        calls = []

        def transport(u):
            calls.append(u)
            if len(calls) == 1:
                raise RuntimeError("proxy down")
            return _result()

        orch = CaptureOrchestrator(settings=Settings(proxy_pool_enabled=True))
        out = orch.capture("https://example.com/", requests_transport=transport, db=db)
        assert out.status_code == 200
        assert len(calls) == 2  # failed over to the second proxy
        degraded = [p for p in db.query(ProxyEndpoint).all() if p.health == "degraded"]
        assert len(degraded) == 1  # the failed proxy was cooled down
    finally:
        db.close(); engine.dispose()


def test_unsafe_post_proxy_failure_is_not_rotated_or_replayed() -> None:
    import pytest

    from scripts.system.site_script_base import ScriptRequestSpec
    from webarchiver.capture.escalation.orchestrator import UnsafePostReplayError
    from webarchiver.db.models import ProxyEndpoint

    db, engine = _db()
    try:
        _apex_id(db)
        db.add_all([
            ProxyEndpoint(proxy_url="http://p1", weight=100),
            ProxyEndpoint(proxy_url="http://p2", weight=90),
        ])
        db.commit()
        spec = ScriptRequestSpec(method="post", url="https://example.com/api")
        calls = []

        def transport(request):
            calls.append(request)
            raise RuntimeError("write outcome unknown")

        with pytest.raises(UnsafePostReplayError, match="will not be retried"):
            CaptureOrchestrator(
                settings=Settings(proxy_pool_enabled=True),
            ).capture(spec, requests_transport=transport, db=db)

        assert calls == [spec]
    finally:
        db.close()
        engine.dispose()


def test_transport_error_without_proxy_reraises_no_unproxied_fallback() -> None:
    db, engine = _db()
    try:
        _apex_id(db)

        def transport(u):
            raise RuntimeError("network down")

        orch = CaptureOrchestrator(settings=Settings(proxy_pool_enabled=False))
        try:
            orch.capture("https://example.com/", requests_transport=transport, db=db)
        except RuntimeError:
            pass
        else:
            raise AssertionError("expected the transport error to propagate (no silent unproxied retry)")
    finally:
        db.close(); engine.dispose()


def test_sticky_requires_login_triggers_proactive_login(monkeypatch) -> None:
    from webarchiver.capture.escalation import credentials
    from webarchiver.capture.escalation.login import LoginResult

    db, engine = _db()
    try:
        apex_id = _apex_id(db)
        credentials.store_credential(db, apex_domain_id=apex_id, login_url="https://example.com/login", username="a", secret="b")
        store = ApexSessionStore(db)
        seeded = store.load(apex_id)
        seeded.flags = {"requires_login": True}
        store.save(seeded)
        db.flush()

        monkeypatch.setattr(
            "webarchiver.capture.escalation.orchestrator.attempt_login",
            lambda *a, **k: LoginResult(True, cookies=[{"name": "sess", "value": "1", "domain": "example.com", "path": "/"}]),
        )
        orch = CaptureOrchestrator(settings=Settings())
        orch.capture("https://example.com/", requests_transport=lambda u: _result(), db=db)
        reloaded = ApexSessionStore(db).load(apex_id)
        assert reloaded.auth_state == "logged_in"
    finally:
        db.close(); engine.dispose()


def test_captcha_token_is_applied_via_browser(monkeypatch) -> None:
    from webarchiver.capture.escalation.adapters import SolveOutcome

    db, engine = _db()
    try:
        _apex_id(db)

        class FakeSolver:
            name = "fake"

            def solve(self, **kwargs):
                return SolveOutcome(solved=True, token="TK")

        monkeypatch.setattr("webarchiver.capture.escalation.orchestrator.select_captcha_solver", lambda s: FakeSolver())
        captured = {}

        def token_transport(url, *, kind, token, storage_state, proxy_url, user_agent):
            captured["token"] = token
            cleared = _result()
            cleared.metadata["cookies"] = [{"name": "cleared", "value": "1", "domain": "example.com", "path": "/"}]
            return cleared

        calls = []
        recaptcha = _result(html='<div class="g-recaptcha" data-sitekey="k"></div>')

        def transport(u):
            calls.append(u)
            return recaptcha if len(calls) == 1 else _result()

        orch = CaptureOrchestrator(settings=Settings(), captcha_token_transport=token_transport)
        out = orch.capture("https://example.com/", requests_transport=transport, db=db)
        assert captured["token"] == "TK"
        assert "escalation" not in out.metadata  # solved -> normal success
        assert {c["name"] for c in ApexSessionStore(db).load(_apex_id(db)).cookies["cookies"]} == {"cleared"}
    finally:
        db.close(); engine.dispose()


def test_orchestrator_uses_injected_captcha_solver_without_registry_monkeypatch() -> None:
    from webarchiver.capture.escalation.adapters import SolveOutcome

    db, engine = _db()
    try:
        _apex_id(db)

        class InjectedSolver:
            name = "injected"

            def solve(self, **kwargs):
                return SolveOutcome(solved=True, token="INJECTED_TOKEN")

        captured = {}

        def token_transport(url, *, kind, token, storage_state, proxy_url, user_agent):
            captured["kind"] = kind
            captured["token"] = token
            cleared = _result()
            cleared.metadata["cookies"] = [{"name": "solved", "value": "1", "domain": "example.com", "path": "/"}]
            return cleared

        recaptcha = _result(html='<div class="g-recaptcha" data-sitekey="k"></div>')
        calls = []

        def transport(u):
            calls.append(u)
            return recaptcha if len(calls) == 1 else _result()

        orch = CaptureOrchestrator(
            settings=Settings(),
            captcha_solver=InjectedSolver(),
            captcha_token_transport=token_transport,
        )
        out = orch.capture("https://example.com/", requests_transport=transport, db=db)

        assert captured == {"kind": "recaptcha", "token": "INJECTED_TOKEN"}
        assert "escalation" not in out.metadata
    finally:
        db.close(); engine.dispose()



def test_proxied_capture_tags_proxy_endpoint_id_in_metadata() -> None:
    from webarchiver.db.models import ProxyEndpoint

    db, engine = _db()
    try:
        _apex_id(db)
        db.add(ProxyEndpoint(proxy_url="http://p1", weight=100))
        db.flush()
        proxy_id = db.query(ProxyEndpoint).one().id

        orch = CaptureOrchestrator(settings=Settings(proxy_pool_enabled=True))
        out = orch.capture("https://example.com/", requests_transport=lambda u: _result(), db=db)

        assert out.status_code == 200
        assert out.metadata["proxy_endpoint_id"] == proxy_id
    finally:
        db.close(); engine.dispose()


def test_unproxied_capture_has_no_proxy_endpoint_id_in_metadata() -> None:
    db, engine = _db()
    try:
        _apex_id(db)
        orch = CaptureOrchestrator(settings=Settings())
        out = orch.capture("https://example.com/", requests_transport=lambda u: _result(), db=db)

        assert out.status_code == 200
        assert "proxy_endpoint_id" not in out.metadata
    finally:
        db.close(); engine.dispose()
