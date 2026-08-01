from __future__ import annotations

from ipaddress import ip_address
from pathlib import Path
from types import SimpleNamespace

import pytest
import xxhash
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult
from webarchiver.capture.budget import BudgetExhausted, slice_budget
from webarchiver.capture.network_policy import NetworkTargetBlocked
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


@pytest.fixture(autouse=True)
def _public_test_dns(monkeypatch) -> None:
    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("93.184.216.34"),),
    )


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
    assert observed["kwargs"].pop("url_validator") is gateway_module.require_public_http_url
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
    assert result.body == b'{"id":17}'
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
        assert fetch_http("https://example.com/protected").body == b"challenge"


def test_active_gateway_auto_reserves_and_explicit_tool_supports_direct_clients(monkeypatch) -> None:
    from webarchiver.capture.politeness import ApexThrottle
    from webarchiver.script_runtime import gateway as gateway_module

    sends: list[str] = []
    limiter = ApexThrottle(windows=((60.0, 18),))

    def fake_request_url(url: str, **kwargs: object) -> CaptureResult:
        sends.append(url)
        return CaptureResult(request_url=url, raw_bytes=b"ok")

    monkeypatch.setattr(gateway_module, "request_url", fake_request_url)
    with bind_runtime(_runtime(rate_limiter=limiter)):
        assert fetch_http("https://www.example.com/article").body == b"ok"
        document = reserve_rate_limit("https://www.example.com/article")
        asset = reserve_rate_limit("https://www.example.com/site.css")
        explicit = reserve_rate_limit("https://www.example.com/data.json", cost=7)
        blocked = reserve_rate_limit("https://www.example.com/another-article")

    assert sends == ["https://www.example.com/article"]
    assert document.allowed is False and document.cost == 10
    assert asset.allowed is True and asset.reserved is True and asset.cost == 1
    assert (
        explicit.allowed is True
        and explicit.reserved is True
        and explicit.cost == 7
    )
    assert blocked.allowed is False and blocked.cost == 10
    assert blocked.retry_after_seconds > 0


def test_gateway_rate_limit_windows_tighten_atomically_without_manual_reserve(
    monkeypatch,
) -> None:
    from webarchiver.capture.politeness import ApexThrottle, RateLimitDeferred
    from webarchiver.script_runtime import gateway as gateway_module

    sends: list[str] = []
    limiter = ApexThrottle(windows=((60.0, 100),))
    monkeypatch.setattr(
        gateway_module,
        "request_url",
        lambda url, **_kwargs: sends.append(url)
        or CaptureResult(request_url=url, raw_bytes=b"ok"),
    )

    with bind_runtime(_runtime(rate_limiter=limiter)):
        assert fetch_http(
            "https://example.com/first",
            rate_limit_windows=((60.0, 10),),
        ).body == b"ok"
        with pytest.raises(RateLimitDeferred):
            fetch_http(
                "https://example.com/second",
                rate_limit_windows=((60.0, 10),),
            )

    assert sends == ["https://example.com/first"]


def test_active_rate_limit_rejects_invalid_cost_without_database_write() -> None:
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
        assert fetch_http("https://example.com/first").body == b"first"
        with pytest.raises(BudgetExhausted, match="fetch budget spent"):
            fetch_playwright("https://example.com/second")

    assert calls == ["https://example.com/first"]


def test_generated_http_gateway_blocks_private_target_before_transport_or_budget(
    monkeypatch,
) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    calls: list[str] = []

    def fake_request_url(url: str, **_kwargs: object) -> CaptureResult:
        calls.append(url)
        return CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            raw_bytes=b"ok",
        )

    monkeypatch.setattr(gateway_module, "request_url", fake_request_url)
    with bind_runtime(_runtime()), slice_budget(max_fetches=1):
        with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
            fetch_http("http://169.254.169.254/latest/meta-data/")
        assert fetch_http("https://example.test/public").body == b"ok"

    assert calls == ["https://example.test/public"]


def test_generated_gateway_blocks_private_dns_and_browser_target(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    monkeypatch.setattr(
        "webarchiver.capture.network_policy._resolve_host_addresses",
        lambda _host, _port: (ip_address("10.20.30.40"),),
    )
    monkeypatch.setattr(
        gateway_module,
        "capture_with_playwright",
        lambda *_args, **_kwargs: pytest.fail("private target reached browser"),
    )

    with bind_runtime(_runtime()), pytest.raises(
        NetworkTargetBlocked,
        match="non_public_target",
    ):
        fetch_playwright("https://internal-looking.example/page")


def test_generated_gateway_rejects_private_final_url(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "request_url",
        lambda url, **_kwargs: CaptureResult(
            request_url=url,
            final_url="http://127.0.0.1/admin",
            status_code=200,
            raw_bytes=b"must-not-be-returned",
        ),
    )

    with bind_runtime(_runtime()), pytest.raises(
        NetworkTargetBlocked,
        match="non_public_target",
    ):
        fetch_http("https://example.test/redirect")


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

    assert result.body == b"accepted"
    assert observed.pop("url_validator") is gateway_module.require_public_http_url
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

    assert all(
        call.pop("url_validator") is gateway_module.require_public_http_url
        for call in calls
    )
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
            assert fetch_http("https://example.com/plain").body == b"ok"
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
            user_agent="gateway-agent",
        )

    assert isinstance(result, FetchResponse)
    assert result.body == b"<html>rendered</html>"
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
    assert observed.pop("url_validator") is gateway_module.require_public_http_url
    assert observed == {
        "url": "https://example.com/app",
        "storage_state": state,
        "proxy": None,
        "user_agent": "gateway-agent",
        "fallback_to_requests": False,
    }


def test_generated_browser_gateway_has_no_raw_proxy_override(monkeypatch) -> None:
    from webarchiver.script_runtime import gateway as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "capture_with_playwright",
        lambda *_args, **_kwargs: pytest.fail("raw proxy reached browser transport"),
    )

    with bind_runtime(_runtime()), pytest.raises(TypeError, match="proxy") as caught:
        fetch_playwright(
            "https://example.test/app",
            proxy="http://user:secret@127.0.0.1:10808",
        )

    assert "secret" not in str(caught.value)
    assert "10808" not in str(caught.value)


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


def test_removed_transport_alias_is_not_exposed() -> None:
    from webarchiver import script_api

    assert not hasattr(script_api, "fetch_requests")


def test_generated_script_base_http_transport_enforces_public_url_policy(
    monkeypatch,
) -> None:
    from scripts.system.script_base import ScriptBase, ScriptRequestSpec
    from webarchiver.capture import requests_capture
    from webarchiver.capture.network_policy import require_public_http_url

    calls: list[tuple[str, dict[str, object]]] = []

    def fake_request_url(url: str, **kwargs: object) -> CaptureResult:
        calls.append((url, dict(kwargs)))
        return CaptureResult(request_url=url, final_url=url, status_code=200)

    monkeypatch.setattr(requests_capture, "request_url", fake_request_url)
    script = ScriptBase()

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        script.request_transport(
            ScriptRequestSpec(method="get", url="http://127.0.0.1/admin")
        )
    result = script.request_transport(
        ScriptRequestSpec(method="get", url="https://example.test/public")
    )

    assert result.status_code == 200
    assert len(calls) == 1
    assert calls[0][0] == "https://example.test/public"
    assert calls[0][1].pop("url_validator") is require_public_http_url
    assert calls[0][1] == {
        "method": "get",
        "request_body": None,
        "request_content_type": None,
    }

    mutated = ScriptRequestSpec(
        method="get",
        url="https://example.test/mutated",
    )
    mutated.extra["proxy"] = "http://127.0.0.1:10808"
    with pytest.raises(
        ValueError,
        match="network routing options are platform-managed",
    ):
        script.request_transport(mutated)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "option",
    [
        "event_hooks",
        "ignore_capture_proxy",
        "mounts",
        "proxies",
        "proxy",
        "transport",
        "trust_env",
        "url_validator",
    ],
)
def test_generated_script_request_spec_rejects_transport_routing_overrides(
    option,
) -> None:
    from scripts.system.script_base import ScriptRequestSpec

    with pytest.raises(
        ValueError,
        match="network routing options are platform-managed",
    ):
        ScriptRequestSpec(
            method="get",
            url="https://example.test/public",
            extra={option: "http://user:secret@127.0.0.1:10808"},
        )


def test_generated_script_base_browser_transport_enforces_public_url_policy(
    monkeypatch,
) -> None:
    from scripts.system.script_base import ScriptBase
    from webarchiver.capture import playwright_capture
    from webarchiver.capture.network_policy import require_public_http_url

    observed: dict[str, object] = {}

    def fake_browser(url: str, **kwargs: object) -> CaptureResult:
        observed.update(url=url, **kwargs)
        return CaptureResult(request_url=url, final_url=url, status_code=200)

    monkeypatch.setattr(playwright_capture, "capture_with_playwright", fake_browser)
    browser_transport = ScriptBase().capture_orchestrator().browser_transport

    with pytest.raises(NetworkTargetBlocked, match="non_public_target"):
        browser_transport("http://169.254.169.254/latest/meta-data/")
    result = browser_transport("https://example.test/app")

    assert result.status_code == 200
    assert observed == {
        "url": "https://example.test/app",
        "url_validator": require_public_http_url,
    }


def test_store_artifact_returns_id_and_flushes(monkeypatch) -> None:
    db = _FakeDb()
    observed: dict[str, object] = {}

    def fake_store(db_arg, data: bytes, content_type: str | None):
        observed.update(db=db_arg, data=data, content_type=content_type)
        return SimpleNamespace(
            id=41,
            file_id=3,
            offset=0,
            size_bytes=len(data),
            content_hash=xxhash.xxh3_128_hexdigest(data),
        )

    monkeypatch.setattr("webarchiver.script_runtime.context.store_artifact", fake_store)
    runtime = _runtime(db)
    checkpoint = runtime.stored_artifact_checkpoint()
    with bind_runtime(runtime):
        artifact_id = store_artifact(bytearray(b"payload"), "application/octet-stream")

    assert artifact_id == 41
    assert observed == {
        "db": db,
        "data": b"payload",
        "content_type": "application/octet-stream",
    }
    assert db.flushes == 1
    assert runtime.stored_artifact_ids_since(checkpoint) == (41,)
