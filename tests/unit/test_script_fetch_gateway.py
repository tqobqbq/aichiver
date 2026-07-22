from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.budget import BudgetExhausted, slice_budget
from webarchiver.db.models import GetCapture, GetUrl, PostCapture
from webarchiver.db.session import Base
from webarchiver.script_api import (
    FetchResponse,
    fetch_http,
    fetch_playwright,
    network_gateway,
    require_rate_limit,
    reserve_rate_limit,
    store_artifact,
)
from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime
from webarchiver.script_runtime.gateway import NetworkGateway


class _FakeDb:
    def __init__(self) -> None:
        self.flushes = 0

    def flush(self) -> None:
        self.flushes += 1


def _runtime(db: object | None = None, *, rate_limiter: object | None = None) -> ScriptRuntime:
    kwargs = {}
    if rate_limiter is not None:
        kwargs["rate_limiter"] = rate_limiter
    return ScriptRuntime(
        db=db or _FakeDb(),  # type: ignore[arg-type]
        script_id=13,
        script_path="/tmp/plans.py",
        scripts_root=Path("/tmp"),
        route_resolver=object(),
        url_pool=SimpleNamespace(),
        **kwargs,
    )


def test_network_gateway_posts_json_through_http_transport(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    observed: dict[str, object] = {}

    def fake_request_url(url: str, **kwargs: object) -> CaptureResult:
        observed["url"] = url
        observed["kwargs"] = kwargs
        return CaptureResult(
            request_url=url,
            final_url="https://api.example/v2/items/17",
            status_code=201,
            content_type="application/json; charset=utf-8",
            raw_bytes=b'{"id":17}',
            metadata={
                "headers": {"X-Request-Id": "request-1"},
                "cookies": [
                    {
                        "name": "session",
                        "value": "abc",
                        "domain": "api.example",
                        "path": "/",
                    }
                ],
            },
        )

    monkeypatch.setattr(gateway_module, "request_url", fake_request_url)
    runtime = _runtime()
    with bind_runtime(runtime):
        gateway = network_gateway()
        result = fetch_http(
            "https://api.example/v2/items",
            method="POST",
            json={"name": "caf\N{LATIN SMALL LETTER E WITH ACUTE}", "active": True},
            headers={"Authorization": "Bearer token"},
            params={"notify": "yes"},
            timeout=3.5,
        )

    assert isinstance(gateway, NetworkGateway)
    assert gateway.runtime is runtime
    assert observed == {
        "url": "https://api.example/v2/items",
        "kwargs": {
            "method": "post",
            "request_body": b'{"name":"caf\xc3\xa9","active":true}',
            "request_content_type": "application/json",
            "headers": {"Authorization": "Bearer token"},
            "params": {"notify": "yes"},
            "timeout": 3.5,
        },
    }
    assert isinstance(result, FetchResponse)
    assert result.content == b'{"id":17}'
    assert result.body == result.content
    assert result.status_code == 201
    assert result.content_type == "application/json; charset=utf-8"
    assert result.cookies == (
        {
            "name": "session",
            "value": "abc",
            "domain": "api.example",
            "path": "/",
        },
    )
    assert not hasattr(result, "headers")


def test_http_transport_never_escalates_to_playwright(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "request_url",
        lambda url, **kwargs: CaptureResult(
            request_url=url,
            status_code=403,
            raw_bytes=b"challenge",
        ),
    )
    monkeypatch.setattr(
        gateway_module,
        "capture_with_playwright",
        lambda *args, **kwargs: pytest.fail("HTTP fetch escalated to Playwright"),
    )

    with bind_runtime(_runtime()):
        assert fetch_http("https://example.com/protected").content == b"challenge"


def test_active_gateway_rate_limit_is_explicit_and_uses_runtime_lru(monkeypatch) -> None:
    from webarchiver.capture.politeness import ApexThrottle
    from webarchiver.script_runtime import gateway as gateway_module
    from webarchiver.storage import shared as storage_shared

    sends: list[str] = []
    limiter = ApexThrottle(windows=((60.0, 18),))

    def fake_request_url(url: str, **kwargs: object) -> CaptureResult:
        sends.append(url)
        return CaptureResult(request_url=url, raw_bytes=b"ok")

    monkeypatch.setattr(gateway_module, "request_url", fake_request_url)
    monkeypatch.setattr(
        storage_shared,
        "get_or_create_apex_domain",
        lambda _db, _url: SimpleNamespace(id=17),
    )

    with bind_runtime(_runtime(rate_limiter=limiter)):
        assert fetch_http("https://www.example.com/article").content == b"ok"
        document = reserve_rate_limit("https://www.example.com/article")
        asset = reserve_rate_limit("https://www.example.com/site.css")
        explicit = reserve_rate_limit("https://www.example.com/data.json", cost=7)
        blocked = reserve_rate_limit("https://www.example.com/another-article")

    assert sends == ["https://www.example.com/article"]
    assert (
        document.allowed is True
        and document.reserved is True
        and document.cost == 10
    )
    assert asset.allowed is True and asset.reserved is True and asset.cost == 1
    assert (
        explicit.allowed is True
        and explicit.reserved is True
        and explicit.cost == 7
    )
    assert blocked.allowed is False and blocked.cost == 10
    assert blocked.retry_after_seconds > 0


def test_active_rate_limit_rejects_invalid_cost_before_apex_write() -> None:
    db = _FakeDb()
    with bind_runtime(_runtime(db)), pytest.raises(ValueError, match="request cost"):
        reserve_rate_limit("https://example.com/data", cost=0)
    assert db.flushes == 0


def test_require_rate_limit_returns_allowed_or_raises_plan_defer() -> None:
    from webarchiver.capture.politeness import RateLimitDeferred
    from webarchiver.script_runtime.contracts import RateLimitDecision

    allowed = RateLimitDecision(17, True, True, 0.0, cost=1)
    denied = RateLimitDecision(17, False, False, 4.5, cost=10)

    assert require_rate_limit(allowed) is allowed
    with pytest.raises(RateLimitDeferred) as raised:
        require_rate_limit(denied, sent_count=2)
    assert raised.value.decision is denied
    assert raised.value.sent_count == 2


def test_gateway_charges_active_plan_budget_before_transport(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    calls: list[str] = []

    def fake_request_url(url: str, **_kwargs: object) -> CaptureResult:
        calls.append(url)
        return CaptureResult(request_url=url, status_code=200, raw_bytes=b"first")

    monkeypatch.setattr(gateway_module, "request_url", fake_request_url)
    with bind_runtime(_runtime()), slice_budget(max_fetches=1):
        assert fetch_http("https://example.com/first").content == b"first"
        with pytest.raises(BudgetExhausted, match="fetch budget spent"):
            fetch_playwright("https://example.com/second")

    assert calls == ["https://example.com/first"]


def test_network_gateway_posts_text_body_with_explicit_content_type(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    observed: dict[str, object] = {}

    def fake_request_url(url: str, **kwargs: object) -> CaptureResult:
        observed.update(kwargs)
        return CaptureResult(request_url=url, status_code=202, raw_bytes=b"accepted")

    monkeypatch.setattr(gateway_module, "request_url", fake_request_url)
    with bind_runtime(_runtime()):
        result = fetch_http(
            "https://example.com/forms",
            method="POST",
            body="name=Lin",
            content_type="application/x-www-form-urlencoded",
        )

    assert result.content == b"accepted"
    assert observed == {
        "method": "post",
        "request_body": b"name=Lin",
        "request_content_type": "application/x-www-form-urlencoded",
    }


def test_network_gateway_distinguishes_json_null_from_missing_json(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    calls: list[dict[str, object]] = []

    def fake_request_url(url: str, **kwargs: object) -> CaptureResult:
        calls.append(dict(kwargs))
        return CaptureResult(request_url=url, status_code=200, raw_bytes=b"ok")

    monkeypatch.setattr(gateway_module, "request_url", fake_request_url)
    with bind_runtime(_runtime()):
        fetch_http("https://example.com/empty", method="POST")
        fetch_http("https://example.com/null", method="POST", json=None)

    assert calls == [
        {
            "method": "post",
            "request_body": b"",
            "request_content_type": None,
        },
        {
            "method": "post",
            "request_body": b"null",
            "request_content_type": "application/json",
        },
    ]


def test_gateway_fetch_does_not_create_url_or_capture_rows(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    db = Session(engine)
    monkeypatch.setattr(
        gateway_module,
        "request_url",
        lambda url, **_: CaptureResult(request_url=url, status_code=200, raw_bytes=b"ok"),
    )
    try:
        with bind_runtime(_runtime(db)):
            assert fetch_http("https://example.com/plain").content == b"ok"
        assert db.query(GetUrl).count() == 0
        assert db.query(GetCapture).count() == 0
        assert db.query(PostCapture).count() == 0
    finally:
        db.close()
        engine.dispose()


def test_playwright_gateway_uses_browser_transport_and_returns_response(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    observed: dict[str, object] = {}

    def fake_playwright(url: str, **kwargs: object) -> CaptureResult:
        observed.update(url=url, **kwargs)
        return CaptureResult(
            request_url=url,
            final_url="https://example.com/app",
            status_code=200,
            content_type="text/html",
            raw_bytes=b"<html>rendered</html>",
            metadata={
                "transport": "playwright",
                "storage_state": {
                    "cookies": [
                        {
                            "name": "browser_session",
                            "value": "xyz",
                            "domain": "example.com",
                            "path": "/",
                        }
                    ],
                    "origins": [],
                },
            },
        )

    monkeypatch.setattr(gateway_module, "capture_with_playwright", fake_playwright)
    state = {"cookies": [{"name": "session", "value": "1"}], "origins": []}
    with bind_runtime(_runtime()):
        result = fetch_playwright(
            "https://example.com/app",
            storage_state=state,
            proxy="http://proxy.example:8080",
            user_agent="gateway-agent",
        )

    assert isinstance(result, FetchResponse)
    assert result.content == b"<html>rendered</html>"
    assert result.body == result.content
    assert result.status_code == 200
    assert result.content_type == "text/html"
    assert result.cookies == (
        {
            "name": "browser_session",
            "value": "xyz",
            "domain": "example.com",
            "path": "/",
        },
    )
    assert observed == {
        "url": "https://example.com/app",
        "storage_state": state,
        "proxy": "http://proxy.example:8080",
        "user_agent": "gateway-agent",
        "fallback_to_requests": False,
    }


def test_gateway_transport_requires_capture_result(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    monkeypatch.setattr(gateway_module, "request_url", lambda url, **kwargs: b"wrong")
    with bind_runtime(_runtime()), pytest.raises(
        TypeError, match="transport must return CaptureResult"
    ):
        fetch_http("https://example.com/wrong")


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), True, "3"])
def test_gateway_rejects_invalid_timeout_before_transport(timeout) -> None:
    with bind_runtime(_runtime()), pytest.raises(ValueError, match="timeout"):
        fetch_http("https://example.com", timeout=timeout)


def test_fetch_requests_remains_a_hidden_compatibility_alias() -> None:
    from webarchiver import script_api

    assert script_api.fetch_requests is script_api.fetch_http
    assert "fetch_requests" not in script_api.__all__


def test_store_artifact_returns_id_and_flushes(monkeypatch) -> None:
    from webarchiver.script_runtime.context import ScriptContext

    db = _FakeDb()
    observed: dict[str, object] = {}

    def fake_store(self, data: bytes, content_type: str | None):
        observed.update(data=data, content_type=content_type, script_id=self.script_id)
        return SimpleNamespace(id=41)

    monkeypatch.setattr(ScriptContext, "store_artifact", fake_store)
    with bind_runtime(_runtime(db)):
        artifact_id = store_artifact(bytearray(b"payload"), "application/octet-stream")

    assert artifact_id == 41
    assert observed == {
        "data": b"payload",
        "content_type": "application/octet-stream",
        "script_id": 13,
    }
    assert db.flushes == 1
