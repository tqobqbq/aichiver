from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from site_package_sdk import auth
from site_package_sdk.aio import auth as async_auth, http as async_http
from site_package_sdk.rpc import RemoteFunction
from tests.helpers.sdk_host import sdk_call


_OLD = {"name": "session", "value": "old", "domain": "example.com", "path": "/"}
_NEW = {"name": "session", "value": "new", "domain": "example.com", "path": "/"}


@dataclass
class Session:
    saved: list[dict] = field(default_factory=lambda: [dict(_OLD)])
    cookies: list[dict] = field(default_factory=list)
    credentials: auth.Credentials | None = field(
        default_factory=lambda: {"username": "user", "password": "password"},
    )
    events: list[str] = field(default_factory=list)

    def restore(self, cookies, **proxy):
        self.events.append("restore")
        self.cookies = [dict(cookie) for cookie in cookies]

    def save(self, site, account, cookies):
        self.events.append("save")
        self.saved = [dict(cookie) for cookie in cookies]

    def handlers(self):
        return {
            "auth.get_cookies": lambda site, account: [dict(cookie) for cookie in self.saved],
            "auth.get_credentials": lambda site, account: self.credentials,
            "auth.set_cookies": self.save,
            "http.set_cookies": self.restore,
            "http.get_cookies": lambda **proxy: [dict(cookie) for cookie in self.cookies],
        }


@pytest.fixture(params=["sync", "async"])
def ensure(request):
    def run(check_login, login, **kwargs):
        if request.param == "sync":
            return auth.ensure_login(
                "example.com", "reader", check_login=check_login, login=login, **kwargs,
            )

        async def check_async():
            await asyncio.sleep(0)
            return check_login()

        async def login_async(credentials):
            await asyncio.sleep(0)
            login(credentials)

        return asyncio.run(async_auth.ensure_login(
            "example.com", "reader", check_login=check_async, login=login_async, **kwargs,
        ))

    return run


def unexpected_login(_credentials):
    pytest.fail("login callback must not run")


def test_auth_exports_include_local_composition_and_remote_storage():
    assert "auth" in __import__("site_package_sdk").__all__
    assert not isinstance(auth.ensure_login, RemoteFunction)
    for name in (
        "list_accounts", "get_credentials", "set_credentials", "get_cookies",
        "set_cookies", "delete_account",
    ):
        function = getattr(auth, name)
        assert isinstance(function, RemoteFunction)
        assert function.name == f"auth.{name}"
        assert getattr(async_auth, name) == function.aio


def test_existing_login_restores_and_saves_refreshed_cookies_without_credentials(ensure):
    session = Session(credentials=None)

    def check():
        session.events.append("check")
        assert session.cookies == [_OLD]
        session.cookies = [dict(_NEW)]
        return True

    with sdk_call(session.handlers()) as host:
        assert ensure(check, unexpected_login, proxy_route="member") == "authenticated"
    assert session.saved == [_NEW]
    assert session.events == ["restore", "check", "save"]
    assert "auth.get_credentials" not in host.names()
    assert [(name, kwargs) for name, _, kwargs in host.calls if name.startswith("http.")] == [
        ("http.set_cookies", {"proxy_url": None, "proxy_route": "member"}),
        ("http.get_cookies", {"proxy_url": None, "proxy_route": "member"}),
    ]


@pytest.mark.parametrize("check_result, credentials, expected", [
    (None, {"username": "user", "password": "password"}, "unknown"),
    (False, None, "missing_credentials"),
])
def test_unknown_and_missing_credentials_do_not_login_or_save(
    ensure, check_result, credentials, expected,
):
    session = Session(credentials=credentials)
    with sdk_call(session.handlers()) as host:
        assert ensure(lambda: check_result, unexpected_login) == expected
    assert session.saved == [_OLD]
    assert "auth.set_cookies" not in host.names()
    assert ("auth.get_credentials" in host.names()) is (check_result is False)


@pytest.mark.parametrize("verified, expected", [
    (True, "authenticated"), (False, "unauthenticated"), (None, "unknown"),
])
def test_login_runs_once_and_only_verified_success_saves(ensure, verified, expected):
    session = Session()
    results = iter([False, verified])

    def check():
        session.events.append("check")
        return next(results)

    def login(credentials):
        session.events.append("login")
        assert credentials == session.credentials
        session.cookies = [dict(_NEW)]
        return True  # Only the subsequent check decides whether login succeeded.

    with sdk_call(session.handlers()):
        assert ensure(check, login) == expected
    assert session.saved == ([_NEW] if verified is True else [_OLD])
    assert session.events == ["restore", "check", "login", "check"] + (
        ["save"] if verified is True else []
    )


@pytest.mark.parametrize("invalid", [0, 1, "<html>login</html>", [], object()])
@pytest.mark.parametrize("after_login", [False, True])
def test_check_result_must_be_exact_boolean_or_none(ensure, invalid, after_login):
    session = Session()
    results = iter([False, invalid] if after_login else [invalid])
    with sdk_call(session.handlers()) as host:
        with pytest.raises(TypeError, match="exactly True, False, or None"):
            ensure(lambda: next(results), lambda _: None)
    assert session.saved == [_OLD]
    assert "auth.set_cookies" not in host.names()


@pytest.mark.parametrize("failure_phase", ["check", "login", "verify"])
def test_callback_exceptions_propagate_without_saving(ensure, failure_phase):
    session = Session()
    failure = RuntimeError("site cannot be reached")
    checks = 0

    def check():
        nonlocal checks
        checks += 1
        if failure_phase == "check" or (failure_phase == "verify" and checks == 2):
            raise failure
        return False

    def login(credentials):
        session.cookies = [dict(_NEW)]
        if failure_phase == "login":
            raise failure

    with sdk_call(session.handlers()) as host:
        with pytest.raises(RuntimeError) as caught:
            ensure(check, login)
    assert caught.value is failure
    assert session.saved == [_OLD]
    assert "auth.set_cookies" not in host.names()


def test_async_callbacks_and_rpc_stay_in_callers_task_and_never_use_sync_rpc(monkeypatch):
    session = Session()
    tasks = []
    checks = iter([False, True])
    handlers = session.handlers() | {
        "http.get": lambda url, **kwargs: next(checks),
        "http.post": lambda url, **kwargs: session.cookies.append(dict(_NEW)),
    }

    async def run():
        parent = asyncio.current_task()

        async def check():
            tasks.append(asyncio.current_task())
            return await async_http.get("https://example.com/account", proxy_route="member")

        async def login(credentials):
            tasks.append(asyncio.current_task())
            assert credentials == session.credentials
            await async_http.post("https://example.com/login", proxy_route="member")

        with sdk_call(handlers) as host:
            def sync_call(*args, **kwargs):
                pytest.fail("async helper made a blocking RPC")

            async def async_call(name, *args, **kwargs):
                tasks.append(asyncio.current_task())
                await asyncio.sleep(0)
                host.calls.append((name, args, kwargs))
                return handlers[name](*args, **kwargs)

            monkeypatch.setattr(host, "call", sync_call)
            monkeypatch.setattr(host, "acall", async_call)
            assert await async_auth.ensure_login(
                "example.com", "reader", check_login=check, login=login, proxy_route="member",
            ) == "authenticated"

        assert tasks and all(task is parent for task in tasks)
        assert host.names() == [
            "auth.get_cookies", "http.set_cookies", "http.get", "auth.get_credentials",
            "http.post", "http.get", "http.get_cookies", "auth.set_cookies",
        ]
        assert all(not callable(value) for _, args, kwargs in host.calls
                   for value in (*args, *kwargs.values()))

    asyncio.run(run())
