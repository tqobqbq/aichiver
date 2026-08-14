from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.escalation import CaptureRequest
from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator
from webarchiver.capture.escalation.session import ApexSessionStore
from webarchiver.db.bootstrap import ensure_default_site_ai_package
from webarchiver.settings import Settings
from webarchiver.storage.shared import get_or_create_apex_domain


@pytest.fixture()
def _db(postgres_session: Session):
    """Return the isolated PostgreSQL session after seeding its FK root."""

    ensure_default_site_ai_package(postgres_session)
    postgres_session.flush()
    engine = postgres_session.get_bind()
    return lambda: (postgres_session, engine)


def _result(
    *,
    status=200,
    html="<html><body>" + "x" * 600 + "</body></html>",
    headers=None,
    content_type="text/html",
):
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
    request = CaptureRequest("https://example.com/")
    orch = CaptureOrchestrator(settings=Settings(escalation_enabled=False))
    out = orch.capture(
        request,
        requests_transport=lambda value: calls.append(value) or _result(),
        db="not-a-session",
    )
    assert calls == [request]
    assert out.status_code == 200


def test_passthrough_when_db_is_not_a_session() -> None:
    orch = CaptureOrchestrator(settings=Settings())
    out = orch.capture(
        CaptureRequest("https://example.com/"),
        requests_transport=lambda _request: _result(html="raw"),
        db=object(),
    )
    assert out.html == "raw"


def test_passive_rate_limit_cost_uses_pre_send_kind_not_actual_response(_db) -> None:
    from webarchiver.capture.contracts import RateLimitDecision

    db, engine = _db()
    observed: list[int] = []

    def reserve(apex_id: int, *, url: str, cost: int, execution_scope):
        assert execution_scope is None
        assert url.startswith("https://example.com/")
        observed.append(cost)
        return RateLimitDecision(
            apex_id=apex_id,
            allowed=True,
            reserved=True,
            retry_after_seconds=0.0,
            cost=cost,
        )

    try:
        orch = CaptureOrchestrator(
            settings=Settings(escalation_enabled=False),
            rate_limit_reserve=reserve,
        )
        # URL intent is document, even though the response turns out non-HTML.
        orch.capture(
            CaptureRequest("https://example.com/articles/7"),
            requests_transport=lambda _request: _result(content_type="image/png"),
            db=db,
        )
        # Unknown extensions are conservative document intent.
        orch.capture(
            CaptureRequest("https://example.com/data.unknown"),
            requests_transport=lambda _request: _result(content_type="image/png"),
            db=db,
        )
        # Known CSS is non-document, even if the response unexpectedly says HTML.
        orch.capture(
            CaptureRequest("https://example.com/site.css"),
            requests_transport=lambda _request: _result(content_type="text/html"),
            db=db,
        )

        assert observed == [10, 10, 1]
    finally:
        db.close()
        engine.dispose()


def test_request_kind_and_explicit_cost_override_url_classification(_db) -> None:
    from webarchiver.capture.contracts import RateLimitDecision

    db, engine = _db()
    observed: list[int] = []

    def reserve(apex_id: int, *, url: str, cost: int, execution_scope):
        assert execution_scope is None
        assert url.startswith("https://example.com/")
        observed.append(cost)
        return RateLimitDecision(apex_id, True, True, 0.0, cost=cost)

    try:
        orch = CaptureOrchestrator(
            settings=Settings(escalation_enabled=False),
            rate_limit_reserve=reserve,
        )
        orch.capture(
            CaptureRequest(
                "https://example.com/data.json",
                request_kind="document",
            ),
            requests_transport=lambda _request: _result(),
            db=db,
        )
        orch.capture(
            CaptureRequest(
                "https://example.com/articles/7",
                request_cost=7,
            ),
            requests_transport=lambda _request: _result(),
            db=db,
        )

        assert observed == [10, 7]
    finally:
        db.close()
        engine.dispose()


def test_post_request_is_preserved_through_requests_tier(_db) -> None:
    db, engine = _db()
    try:
        request = CaptureRequest(
            method="post",
            url="https://example.com/api",
            request_body=b"a=1",
            request_content_type="application/x-www-form-urlencoded",
            extra={"headers": {"X-Test": "yes"}},
        )
        seen = []
        orch = CaptureOrchestrator(settings=Settings())
        out = orch.capture(
            request,
            requests_transport=lambda value: seen.append(value) or _result(),
            db=db,
        )

        assert out.status_code == 200
        assert seen == [request]
    finally:
        db.close()
        engine.dispose()


def test_post_request_is_preserved_through_browser_tier(_db) -> None:
    """tier_floor=browser dispatches a POST exactly once, via capture_request."""
    db, engine = _db()
    try:
        apex_id = _apex_id(db)
        store = ApexSessionStore(db)
        state = store.load(apex_id)
        state.tier_floor = "browser"
        store.save(state)
        db.commit()

        request = CaptureRequest(
            method="post",
            url="https://example.com/api",
            request_body=b"a=1",
            request_content_type="application/x-www-form-urlencoded",
        )
        seen = []

        class Browser:
            def __call__(self, url):
                raise AssertionError(
                    f"POST must not be downgraded to browser GET: {url}"
                )

            def capture_request(self, request):
                seen.append(request)
                return _result(
                    html="<html><body>" + "rendered " * 100 + "</body></html>"
                )

        orch = CaptureOrchestrator(settings=Settings(), browser_transport=Browser())
        out = orch.capture(
            request,
            requests_transport=lambda request: (_ for _ in ()).throw(
                AssertionError("browser tier must not call requests transport")
            ),
            db=db,
        )

        assert out.status_code == 200
        assert seen == [request]
    finally:
        db.close()
        engine.dispose()


def test_unsafe_post_never_replays_when_requests_result_needs_browser(_db) -> None:
    db, engine = _db()
    try:
        request = CaptureRequest(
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
            request,
            requests_transport=lambda request: request_calls.append(request) or first,
            db=db,
        )

        assert out is first
        assert request_calls == [request]
        assert browser_calls == []
        assert out.metadata["escalation"]["outcome"] == "blocked"
        assert out.metadata["escalation"]["replay_suppressed"] is True
    finally:
        db.close()
        engine.dispose()


def test_browser_tier_post_fails_closed_without_capture_request_support(_db) -> None:
    from webarchiver.capture.escalation.orchestrator import UnsafePostReplayError

    db, engine = _db()
    try:
        apex_id = _apex_id(db)
        store = ApexSessionStore(db)
        state = store.load(apex_id)
        state.tier_floor = "browser"
        store.save(state)
        db.commit()

        request = CaptureRequest(
            method="post",
            url="https://example.com/api",
            request_body=b"a=1",
            request_content_type="application/x-www-form-urlencoded",
        )
        orch = CaptureOrchestrator(
            settings=Settings(),
            browser_transport=lambda url: _result(),
        )

        # The fire-once guard cannot know whether the failure happened before
        # or after dispatch, so even a config error fails closed.
        with pytest.raises(
            UnsafePostReplayError, match="will not be retried"
        ) as excinfo:
            orch.capture(
                request,
                requests_transport=lambda request: _result(
                    html='<div id="root"></div>'
                ),
                db=db,
            )
        assert "does not support CaptureRequest POSTs" in str(excinfo.value.__cause__)
    finally:
        db.close()
        engine.dispose()


def test_tier_floor_browser_executes_unsafe_post_only_once(_db) -> None:
    db, engine = _db()
    try:
        apex_id = _apex_id(db)
        store = ApexSessionStore(db)
        state = store.load(apex_id)
        state.tier_floor = "browser"
        store.save(state)
        db.commit()

        request = CaptureRequest(method="post", url="https://example.com/api")
        browser_calls = []

        class Browser:
            def capture_request(self, request):
                browser_calls.append(request)
                return _result()

        out = CaptureOrchestrator(
            settings=Settings(),
            browser_transport=Browser(),
        ).capture(
            request,
            requests_transport=lambda request: (_ for _ in ()).throw(
                AssertionError("browser tier must not call requests transport")
            ),
            db=db,
        )

        assert out.status_code == 200
        assert browser_calls == [request]
    finally:
        db.close()
        engine.dispose()


def test_clean_requests_capture_is_returned_and_learns_nothing_bad(_db) -> None:
    db, engine = _db()
    try:
        _apex_id(db)
        orch = CaptureOrchestrator(settings=Settings())
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: _result(),
            db=db,
        )
        assert out.status_code == 200
        assert "escalation" not in out.metadata
        state = ApexSessionStore(db).load(_apex_id(db))
        assert state.tier_floor == "requests"
        # A pristine session writes no row (no write amplification at scale).
        from webarchiver.db.models import ApexSession

        assert db.query(ApexSession).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_empty_shell_escalates_to_browser_and_pins_tier_floor(_db) -> None:
    db, engine = _db()
    try:
        browser_calls = []

        def browser(url):
            browser_calls.append(url)
            return _result(html="<html><body>" + "rendered " * 100 + "</body></html>")

        orch = CaptureOrchestrator(settings=Settings(), browser_transport=browser)
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: _result(html='<div id="root"></div>'),
            db=db,
        )
        assert browser_calls == ["https://example.com/"]
        assert "rendered" in out.html
        assert ApexSessionStore(db).load(_apex_id(db)).tier_floor == "browser"
    finally:
        db.close()
        engine.dispose()


def test_unsolvable_cloudflare_tags_challenge(_db) -> None:
    db, engine = _db()
    try:
        cf = _result(
            status=503,
            html="<title>Just a moment...</title><div id='challenge-platform'></div>",
            headers={"server": "cloudflare", "content-type": "text/html"},
        )
        orch = CaptureOrchestrator(settings=Settings(), browser_transport=lambda u: cf)
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: cf,
            db=db,
        )
        assert out.metadata["escalation"]["outcome"] == "challenge"
        assert out.metadata["escalation"]["challenge_kind"] == "cloudflare"
    finally:
        db.close()
        engine.dispose()


def test_recaptcha_without_solver_tags_challenge(_db) -> None:
    db, engine = _db()
    try:
        page = _result(
            html='<form><div class="g-recaptcha" data-sitekey="k"></div></form>'
        )
        orch = CaptureOrchestrator(
            settings=Settings(), browser_transport=lambda u: page
        )
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: page,
            db=db,
        )
        assert out.metadata["escalation"]["outcome"] == "challenge"
        assert out.metadata["escalation"]["challenge_kind"] == "recaptcha"
    finally:
        db.close()
        engine.dispose()


def test_cookies_from_requests_persist_to_apex_session(_db) -> None:
    db, engine = _db()
    try:
        result = _result()
        result.metadata["cookies"] = [
            {"name": "sid", "value": "v", "domain": "example.com", "path": "/"}
        ]
        orch = CaptureOrchestrator(settings=Settings())
        orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: result,
            db=db,
        )
        state = ApexSessionStore(db).load(_apex_id(db))
        assert state.has_cookies()
        assert {c["name"] for c in state.cookies["cookies"]} == {"sid"}
    finally:
        db.close()
        engine.dispose()


def test_proxy_failure_cools_down_and_fails_over(_db) -> None:
    from webarchiver.db.models import ProxyEndpoint

    db, engine = _db()
    try:
        _apex_id(db)
        db.add_all(
            [
                ProxyEndpoint(proxy_url="http://p1", weight=100),
                ProxyEndpoint(proxy_url="http://p2", weight=90),
            ]
        )
        db.flush()
        calls = []

        def transport(u):
            calls.append(u)
            if len(calls) == 1:
                raise RuntimeError("proxy down")
            return _result()

        orch = CaptureOrchestrator(settings=Settings(proxy_pool_enabled=True))
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=transport,
            db=db,
        )
        assert out.status_code == 200
        assert len(calls) == 2  # failed over to the second proxy
        degraded = [p for p in db.query(ProxyEndpoint).all() if p.health == "degraded"]
        assert len(degraded) == 1  # the failed proxy was cooled down
    finally:
        db.close()
        engine.dispose()


def test_temporarily_exhausted_proxy_pool_defers_without_direct_fetch(_db) -> None:
    from webarchiver.capture.escalation.proxy_pool import clear_proxy_endpoint_cache
    from webarchiver.db.models import ProxyEndpoint
    from webarchiver.capture.contracts import CaptureDeferred

    db, engine = _db()
    calls: list[object] = []
    try:
        _apex_id(db)
        retry_at = datetime.now(UTC) + timedelta(minutes=5)
        db.add(
            ProxyEndpoint(
                proxy_url="http://cooling-proxy",
                weight=100,
                health="degraded",
                cooldown_until=retry_at,
            )
        )
        db.commit()
        clear_proxy_endpoint_cache()

        with pytest.raises(CaptureDeferred) as caught:
            CaptureOrchestrator(
                settings=Settings(proxy_pool_enabled=True),
            ).capture(
                CaptureRequest("https://example.com/"),
                requests_transport=lambda request: calls.append(request) or _result(),
                db=db,
            )

        assert caught.value.reason == "proxy_pool_cooldown"
        assert caught.value.not_before is not None
        assert caught.value.not_before >= retry_at - timedelta(seconds=1)
        assert calls == []
    finally:
        clear_proxy_endpoint_cache()
        db.close()
        engine.dispose()


def test_enabled_pool_without_configured_endpoints_may_fetch_directly(_db) -> None:
    db, engine = _db()
    calls: list[object] = []
    try:
        _apex_id(db)
        result = CaptureOrchestrator(
            settings=Settings(proxy_pool_enabled=True),
        ).capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda request: calls.append(request) or _result(),
            db=db,
        )

        assert result.status_code == 200
        assert calls == [CaptureRequest("https://example.com/")]
    finally:
        db.close()
        engine.dispose()


def test_unsafe_post_proxy_failure_is_not_rotated_or_replayed(_db) -> None:
    from webarchiver.capture.escalation.orchestrator import UnsafePostReplayError
    from webarchiver.db.models import ProxyEndpoint

    db, engine = _db()
    try:
        _apex_id(db)
        db.add_all(
            [
                ProxyEndpoint(proxy_url="http://p1", weight=100),
                ProxyEndpoint(proxy_url="http://p2", weight=90),
            ]
        )
        db.commit()
        request = CaptureRequest(method="post", url="https://example.com/api")
        calls = []

        def transport(request):
            calls.append(request)
            raise RuntimeError("write outcome unknown")

        with pytest.raises(UnsafePostReplayError, match="will not be retried"):
            CaptureOrchestrator(
                settings=Settings(proxy_pool_enabled=True),
            ).capture(request, requests_transport=transport, db=db)

        assert calls == [request]
    finally:
        db.close()
        engine.dispose()


def test_transport_error_without_proxy_reraises_no_unproxied_fallback(_db) -> None:
    db, engine = _db()
    try:
        _apex_id(db)

        def transport(u):
            raise RuntimeError("network down")

        orch = CaptureOrchestrator(settings=Settings(proxy_pool_enabled=False))
        try:
            orch.capture(
                CaptureRequest("https://example.com/"),
                requests_transport=transport,
                db=db,
            )
        except RuntimeError:
            pass
        else:
            raise AssertionError(
                "expected the transport error to propagate (no silent unproxied retry)"
            )
    finally:
        db.close()
        engine.dispose()


def test_sticky_requires_login_triggers_proactive_login(monkeypatch, _db) -> None:
    from webarchiver.capture.escalation import credentials
    from webarchiver.capture.escalation.login import LoginResult

    db, engine = _db()
    try:
        apex_id = _apex_id(db)
        credentials.store_credential(
            db,
            apex_domain_id=apex_id,
            login_url="https://example.com/login",
            username="a",
            secret="b",
        )
        store = ApexSessionStore(db)
        seeded = store.load(apex_id)
        seeded.flags = {"requires_login": True}
        store.save(seeded)
        db.flush()

        monkeypatch.setattr(
            "webarchiver.capture.escalation.orchestrator.attempt_login",
            lambda *a, **k: LoginResult(
                True,
                cookies=[
                    {"name": "sess", "value": "1", "domain": "example.com", "path": "/"}
                ],
            ),
        )
        orch = CaptureOrchestrator(settings=Settings())
        orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: _result(),
            db=db,
        )
        reloaded = ApexSessionStore(db).load(apex_id)
        assert reloaded.auth_state == "logged_in"
    finally:
        db.close()
        engine.dispose()


def test_captcha_token_is_applied_via_browser(monkeypatch, _db) -> None:
    from webarchiver.capture.escalation.adapters import SolveOutcome

    db, engine = _db()
    try:
        _apex_id(db)

        class FakeSolver:
            name = "fake"

            def solve(self, **kwargs):
                return SolveOutcome(solved=True, token="TK")

        monkeypatch.setattr(
            "webarchiver.capture.escalation.orchestrator.select_captcha_solver",
            lambda s: FakeSolver(),
        )
        captured = {}

        def token_transport(url, *, kind, token, storage_state, proxy_url, user_agent):
            captured["token"] = token
            cleared = _result()
            cleared.metadata["cookies"] = [
                {"name": "cleared", "value": "1", "domain": "example.com", "path": "/"}
            ]
            return cleared

        calls = []
        recaptcha = _result(html='<div class="g-recaptcha" data-sitekey="k"></div>')

        def transport(u):
            calls.append(u)
            return recaptcha if len(calls) == 1 else _result()

        orch = CaptureOrchestrator(
            settings=Settings(), captcha_token_transport=token_transport
        )
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=transport,
            db=db,
        )
        assert captured["token"] == "TK"
        assert "escalation" not in out.metadata  # solved -> normal success
        assert {
            c["name"]
            for c in ApexSessionStore(db).load(_apex_id(db)).cookies["cookies"]
        } == {"cleared"}
    finally:
        db.close()
        engine.dispose()


def test_orchestrator_uses_injected_captcha_solver_without_registry_monkeypatch(
    _db,
) -> None:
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
            cleared.metadata["cookies"] = [
                {"name": "solved", "value": "1", "domain": "example.com", "path": "/"}
            ]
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
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=transport,
            db=db,
        )

        assert captured == {"kind": "recaptcha", "token": "INJECTED_TOKEN"}
        assert "escalation" not in out.metadata
    finally:
        db.close()
        engine.dispose()


def test_proxied_capture_tags_proxy_endpoint_id_in_metadata(_db) -> None:
    from webarchiver.db.models import ProxyEndpoint

    db, engine = _db()
    try:
        _apex_id(db)
        db.add(ProxyEndpoint(proxy_url="http://p1", weight=100))
        db.flush()
        proxy_id = db.query(ProxyEndpoint).one().id

        orch = CaptureOrchestrator(settings=Settings(proxy_pool_enabled=True))
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: _result(),
            db=db,
        )

        assert out.status_code == 200
        assert out.metadata["proxy_endpoint_id"] == proxy_id
    finally:
        db.close()
        engine.dispose()


def test_unproxied_capture_has_no_proxy_endpoint_id_in_metadata(_db) -> None:
    db, engine = _db()
    try:
        _apex_id(db)
        orch = CaptureOrchestrator(settings=Settings())
        out = orch.capture(
            CaptureRequest("https://example.com/"),
            requests_transport=lambda _request: _result(),
            db=db,
        )

        assert out.status_code == 200
        assert "proxy_endpoint_id" not in out.metadata
    finally:
        db.close()
        engine.dispose()


def test_capture_charges_the_active_slice_budget_before_any_send() -> None:
    """The orchestrator is the budget choke point: a spent plan slice raises
    BudgetExhausted before the transport fires, so nested routed captures
    inside a plan run are metered too."""
    import pytest

    from webarchiver.capture.budget import BudgetExhausted, slice_budget

    calls: list[CaptureRequest] = []
    orch = CaptureOrchestrator(settings=Settings(escalation_enabled=False))
    request = CaptureRequest("https://example.com/")

    with slice_budget(max_fetches=1):
        orch.capture(
            request,
            requests_transport=lambda value: calls.append(value) or _result(),
            db=None,
        )
        with pytest.raises(BudgetExhausted):
            orch.capture(
                request,
                requests_transport=lambda value: calls.append(value) or _result(),
                db=None,
            )

    assert calls == [request]


def test_passive_capture_rate_limit_denial_happens_before_transport(_db) -> None:
    from webarchiver.capture.politeness import ApexThrottle, RateLimitDeferred

    db, engine = _db()
    try:
        _apex_id(db)
        limiter = ApexThrottle(windows=((60.0, 10),))
        assert limiter.reserve("example.com", cost=10).allowed is True
        calls: list[str] = []
        orch = CaptureOrchestrator(
            settings=Settings(escalation_enabled=False),
            rate_limit_reserve=lambda apex_id, *, url, cost, execution_scope: limiter.reserve(
                apex_id,
                cost=cost,
                execution_scope=execution_scope,
            ),
        )

        with pytest.raises(RateLimitDeferred) as exc_info:
            orch.capture(
                CaptureRequest("https://example.com/"),
                requests_transport=lambda request: calls.append(request.url)
                or _result(),
                db=db,
            )

        assert calls == []
        assert exc_info.value.decision.apex_id == "example.com"
        assert exc_info.value.decision.allowed is False
        assert exc_info.value.sent_count == 0
    finally:
        db.close()
        engine.dispose()


def test_injected_rate_limit_seam_receives_canonical_apex_and_may_return_true(_db) -> None:
    db, engine = _db()
    observed: list[tuple[str, str, int]] = []
    calls: list[str] = []

    def reserve(apex_hostname: str, *, url: str, cost: int, execution_scope):
        assert execution_scope is None
        observed.append((apex_hostname, url, cost))
        return True

    try:
        _apex_id(db)
        orch = CaptureOrchestrator(
            settings=Settings(escalation_enabled=False),
            rate_limit_reserve=reserve,
        )

        result = orch.capture(
            CaptureRequest("https://example.com/unlimited-route"),
            requests_transport=lambda request: calls.append(request.url) or _result(),
            db=db,
        )

        assert result.status_code == 200
        assert observed == [
            ("example.com", "https://example.com/unlimited-route", 10),
        ]
        assert calls == ["https://example.com/unlimited-route"]
    finally:
        db.close()
        engine.dispose()


def test_later_escalation_rate_limit_reports_an_earlier_started_get(_db) -> None:
    import pytest

    from webarchiver.capture.politeness import ApexThrottle, RateLimitDeferred

    db, engine = _db()
    try:
        limiter = ApexThrottle(windows=((60.0, 10),))
        requests_calls: list[object] = []
        browser_calls: list[str] = []
        orch = CaptureOrchestrator(
            settings=Settings(),
            browser_transport=lambda url: browser_calls.append(url) or _result(),
            rate_limit_reserve=lambda apex_id, *, url, cost, execution_scope: limiter.reserve(
                apex_id,
                cost=cost,
                execution_scope=execution_scope,
            ),
        )

        with pytest.raises(RateLimitDeferred) as exc_info:
            orch.capture(
                CaptureRequest("https://example.com/"),
                requests_transport=lambda request: requests_calls.append(request)
                or _result(html='<div id="root"></div>'),
                db=db,
            )

        assert len(requests_calls) == 1
        assert browser_calls == []
        assert exc_info.value.sent_count == 1
    finally:
        db.close()
        engine.dispose()
