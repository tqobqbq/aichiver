from __future__ import annotations

import builtins
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.orm import Session

from aichiver.site_ai.runtime.context.base import (
    DatabaseSession,
    DirectContextDependencies,
    RouteIdentity,
)
from aichiver.site_ai.runtime.context.browser import DirectBrowserClient
from aichiver.site_ai.runtime.context.factory import DirectContextFactory
from aichiver.site_ai.runtime.context.http import DirectHttpClient
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    UNAVAILABLE_LEARNING,
)


class _Unused:
    pass


class _BytesSubclass(bytes):
    pass


def test_database_facade_uses_root_session_without_transaction_controls() -> None:
    class ScalarSession(Session):
        def scalar(self, statement, params=None, **kwargs):
            del statement, params, kwargs
            return 7

    with ScalarSession() as session:
        database = DatabaseSession(session)
        assert database.scalar("SELECT 7") == 7
        assert not hasattr(database, "commit")
        assert not hasattr(database, "rollback")
        assert not hasattr(database, "close")


def test_direct_http_returns_typed_response_and_keeps_localhost_reachable() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "127.0.0.1"
        return httpx.Response(
            200,
            headers={"Content-Type": "text/plain"},
            content=b"local",
            request=request,
        )

    raw = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        response = DirectHttpClient(raw).get("http://127.0.0.1:9123/test")
    finally:
        raw.close()
    assert response.body == b"local"
    assert response.requested_url == "http://127.0.0.1:9123/test"
    assert response.final_url == "http://127.0.0.1:9123/test"


@pytest.mark.parametrize(
    "body",
    ["text", bytearray(b"mutable"), memoryview(b"view"), _BytesSubclass(b"sub")],
)
def test_direct_http_post_rejects_non_exact_bytes_before_transport(
    body: object,
) -> None:
    sends = 0

    def forbidden_transport(request: httpx.Request) -> httpx.Response:
        nonlocal sends
        sends += 1
        return httpx.Response(200, request=request)

    raw = httpx.Client(transport=httpx.MockTransport(forbidden_transport))
    try:
        with pytest.raises(TypeError, match="fetch body must be bytes"):
            DirectHttpClient(raw).post(
                "https://example.com/submit",
                body=body,  # type: ignore[arg-type]
            )
    finally:
        raw.close()

    assert sends == 0


def test_direct_http_none_timeout_preserves_client_default() -> None:
    observed: list[dict[str, float | None]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        observed.append(request.extensions["timeout"])
        return httpx.Response(200, request=request)

    raw = httpx.Client(
        transport=httpx.MockTransport(respond),
        timeout=httpx.Timeout(17.0),
    )
    try:
        direct = DirectHttpClient(raw)
        direct.get("https://example.com/get", timeout_seconds=None)
        direct.post(
            "https://example.com/post",
            body=b"payload",
            timeout_seconds=None,
        )
        direct.get("https://example.com/override", timeout_seconds=2.5)
    finally:
        raw.close()

    assert observed[:2] == [
        {"connect": 17.0, "read": 17.0, "write": 17.0, "pool": 17.0},
        {"connect": 17.0, "read": 17.0, "write": 17.0, "pool": 17.0},
    ]
    assert observed[2] == {
        "connect": 2.5,
        "read": 2.5,
        "write": 2.5,
        "pool": 2.5,
    }


def test_direct_http_request_cookies_keep_scope_and_duplicate_names() -> None:
    observed: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        observed.append(request.headers.get("cookie", ""))
        return httpx.Response(200, request=request)

    cookies = (
        {
            "name": "sid",
            "value": "root",
            "domain": "example.com",
            "path": "/",
        },
        {
            "name": "sid",
            "value": "private",
            "domain": "example.com",
            "path": "/private",
        },
        {
            "name": "sid",
            "value": "foreign",
            "domain": "other.test",
            "path": "/",
        },
        {
            "name": "secure-only",
            "value": "yes",
            "domain": "example.com",
            "path": "/",
            "secure": True,
        },
    )
    raw = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        direct = DirectHttpClient(raw)
        direct.get("https://example.com/private/page", cookies=cookies)
        direct.get("http://example.com/private/page", cookies=cookies)
        direct.get("https://other.test/private/page", cookies=cookies)
        direct.get(
            "https://sub.example.com/private/page",
            cookies=(
                {
                    "name": "scope",
                    "value": "host-only",
                    "domain": "example.com",
                    "path": "/",
                },
                {
                    "name": "scope",
                    "value": "domain-wide",
                    "domain": ".example.com",
                    "path": "/",
                },
            ),
        )
    finally:
        raw.close()

    assert observed == [
        "sid=private; sid=root; secure-only=yes",
        "sid=private; sid=root",
        "sid=foreign",
        "scope=domain-wide",
    ]


def test_direct_http_response_cookies_keep_duplicate_name_scopes() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers=[
                (
                    "Set-Cookie",
                    "sid=root; Path=/; HttpOnly; SameSite=Lax",
                ),
                ("Set-Cookie", "sid=private; Path=/private; Secure"),
            ],
            request=request,
        )

    raw = httpx.Client(transport=httpx.MockTransport(respond))
    try:
        response = DirectHttpClient(raw).get("https://example.com/private/page")
    finally:
        raw.close()

    cookies = {cookie["path"]: cookie for cookie in response.cookies}
    assert set(cookies) == {"/", "/private"}
    assert cookies["/"] == {
        "name": "sid",
        "value": "root",
        "domain": "example.com",
        "path": "/",
        "secure": False,
        "httpOnly": True,
        "sameSite": "Lax",
    }
    assert cookies["/private"] == {
        "name": "sid",
        "value": "private",
        "domain": "example.com",
        "path": "/private",
        "secure": True,
        "httpOnly": False,
    }


def test_direct_browser_has_no_http_fallback_api() -> None:
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        DirectBrowserClient(fallback_http=_Unused())  # type: ignore[call-arg]


def test_direct_browser_import_failure_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = builtins.__import__

    def import_without_playwright(
        name: str,
        globals: object = None,
        locals: object = None,
        fromlist: object = (),
        level: int = 0,
    ) -> object:
        if name == "playwright.sync_api":
            raise ModuleNotFoundError("playwright is not installed")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", import_without_playwright)

    with pytest.raises(RuntimeError, match="browser support is unavailable"):
        DirectBrowserClient().fetch("https://example.com/")


def test_direct_browser_missing_chromium_capability_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class PlaywrightManager:
        def start(self) -> object:
            return SimpleNamespace(chromium=None)

        def stop(self) -> None:
            return None

    real_import = builtins.__import__
    fake_sync_api = SimpleNamespace(sync_playwright=PlaywrightManager)

    def import_without_chromium(
        name: str,
        globals: object = None,
        locals: object = None,
        fromlist: object = (),
        level: int = 0,
    ) -> object:
        if name == "playwright.sync_api":
            return fake_sync_api
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", import_without_chromium)

    with pytest.raises(RuntimeError, match="Chromium capability is unavailable"):
        DirectBrowserClient().fetch("https://example.com/")


def test_phase_contexts_do_not_offer_frontend_registration(
    tmp_path: Path,
) -> None:
    with Session() as session:
        dependencies = DirectContextDependencies(
            session=session,
            http=_Unused(),
            browser=_Unused(),
            archive=_Unused(),
            learning=UNAVAILABLE_LEARNING,
            urls=_Unused(),
            periodic=_Unused(),
            url_blacklist=_Unused(),
            packages=_Unused(),
            store_artifact=lambda *args, **kwargs: None,
            scratch=tmp_path,
            resources_factory=lambda package_id: (
                tmp_path / f"resources-{package_id}"
            ),
            apex_resolver=lambda apex_id: RouteIdentity(
                package_id=99,
                apex_domain_id=apex_id,
                apex_hostname="target.example",
            ),
        )
        for package_id in (-5, 99):
            (tmp_path / f"resources-{package_id}").mkdir()
        factory = DirectContextFactory(dependencies)
        identity = RouteIdentity(
            package_id=-5,
            apex_domain_id=2,
            apex_hostname="source.example",
        )
        prepare = factory.lifecycle_prepare(identity)
        operation_contexts = (
            prepare,
            factory.process(identity),
            factory.periodic(identity),
            factory.frontend_action(RouteIdentity(-5, None, None)),
            factory.lifecycle_trial(identity),
        )
        for context in operation_contexts:
            assert not hasattr(context, "frontend")
            assert context.learning is dependencies.learning
            assert context.resources == tmp_path / "resources--5"
            assert not hasattr(context.learning, "reserve_fast_feedback")
            assert not hasattr(context.learning, "cancel_fast_feedback")
        render = factory.render(identity)
        assert not hasattr(render, "frontend")
        assert not hasattr(render, "learning")
        assert render.resources == tmp_path / "resources--5"

        apex_view = factory.periodic(RouteIdentity(-5, None, None)).for_apex(7)
        assert apex_view.package_id == -5
        assert apex_view.apex_domain_id == 7
        assert apex_view.apex_hostname == "target.example"


def test_context_resources_reject_a_replaced_symlink(tmp_path: Path) -> None:
    resources = tmp_path / "resources"
    outside = tmp_path / "outside"
    outside.mkdir()
    resources.symlink_to(outside, target_is_directory=True)
    with Session() as session:
        dependencies = DirectContextDependencies(
            session=session,
            http=_Unused(),
            browser=_Unused(),
            archive=_Unused(),
            learning=UNAVAILABLE_LEARNING,
            urls=_Unused(),
            periodic=_Unused(),
            url_blacklist=_Unused(),
            packages=_Unused(),
            store_artifact=lambda *args, **kwargs: None,
            scratch=tmp_path,
            resources_factory=lambda _package_id: resources,
            apex_resolver=lambda apex_id: RouteIdentity(
                package_id=9,
                apex_domain_id=apex_id,
                apex_hostname="target.example",
            ),
        )
        factory = DirectContextFactory(dependencies)

        with pytest.raises(ValueError, match="package resources"):
            factory.route(RouteIdentity(9, None, None))


def test_route_identity_represents_unknown_apex_before_admission() -> None:
    identity = RouteIdentity(
        package_id=0,
        apex_domain_id=None,
        apex_hostname="new.example",
    )
    assert identity.apex_domain_id is None
    assert identity.apex_hostname == "new.example"
