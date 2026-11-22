"""Account login through a real Cell, host Cookie jar and SDK transaction stages."""

from contextlib import closing
from time import monotonic
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select

from aichiver.db.models import SiteAccount
from aichiver.infra.http import DirectHttpClient
from aichiver.packages.context.auth import DirectAuth
from aichiver.packages.contracts import PackageContractError
from aichiver.packages.runtime import PackageRuntime
from tests.integration.packages.test_failure_receipts import flow as flow
from tests.integration.packages.test_stage_commits import sdk


@pytest.mark.parametrize("asynchronous", [False, True])
def test_login_cookies_survive_calls_and_switch_accounts_without_mixing(flow, asynchronous):
    requests = []

    def website(request):
        cookies = request.headers.get("cookie", "")
        requests.append((request.method, request.url.path, cookies))
        if request.url.path == "/login":
            fields = parse_qs(request.content.decode())
            assert fields["password"] == ["test-password"]
            name = fields["username"][0]
            return httpx.Response(302, stream=httpx.ByteStream(b""), headers={
                "location": "/account", "set-cookie": f"sid={name}; Path=/; HttpOnly; Secure",
            })
        assert request.url.path == "/account"
        body = b'<span data-current-user="yes"></span>' if "sid=" in cookies else b'<form id="login"></form>'
        return httpx.Response(200, stream=httpx.ByteStream(body))

    source = flow.environment.snapshot.source
    prefix, await_ = ("async ", "await ") if asynchronous else ("", "")
    sdk_module = "site_package_sdk.aio" if asynchronous else "site_package_sdk"
    (source / "router.py").write_text(f'''
from urllib.parse import urlencode
from selectolax.parser import HTMLParser
from {sdk_module} import auth, http

{prefix}def run(accounts):
    results = []
    {prefix}def check_login():
        response = {await_}http.get("https://example.com/account")
        document = HTMLParser(response.decoded_body())
        if document.css_first("[data-current-user]") is not None:
            return True
        if document.css_first("form#login") is not None:
            return False
        return None

    {prefix}def login(credentials):
        {await_}http.post("https://example.com/login", body=urlencode(credentials).encode(),
                        content_type="application/x-www-form-urlencoded")

    for account in accounts:
        status = {await_}auth.ensure_login({flow.request.apex_domain_id}, account, check_login=check_login, login=login)
        results.append([account, status, {await_}http.get_cookies()])
    return results

def select(url, function_name, kwargs):
    return run(**kwargs)
''')
    (source / "lifecycle.py").write_text(f'''
from . import router

def prepare():
    pass

{prefix}def trial():
    result = {await_}router.run([0, 1])
    assert all(item[1] == "authenticated" for item in result)
''')
    with flow.sessions.begin() as db:
        auth = DirectAuth(db)
        for account_id, name in enumerate(("alice", "bob")):
            auth.set_credentials(flow.request.apex_domain_id, account_id, username=name, password="test-password")
        auth.set_cookies(flow.request.apex_domain_id, 0, [
            {"name": "preference", "value": "compact", "domain": "example.com"},
        ])

    with httpx.Client(transport=httpx.MockTransport(website), follow_redirects=True) as transport:
        with DirectHttpClient(transport) as http:
            flow.environment.http = http
            flow.environment.reserve_http = lambda url, deadline: None
            with closing(PackageRuntime(
                lambda package_id: flow.environment.snapshot,
                environment_factory=lambda source, runtime: flow.environment,
                startup_timeout=10,
            )) as runtime:
                runtime.validate(flow.environment.snapshot, deadline_monotonic=monotonic() + 20)
                with flow.sessions() as db:
                    auth = DirectAuth(db)
                    assert [cookie["name"] for cookie in auth.get_cookies(flow.request.apex_domain_id, 0)] == ["preference"]
                    assert auth.get_cookies(flow.request.apex_domain_id, 1) == []
                assert sum(method == "POST" for method, _, _ in requests) == 2
                for _ in range(2):
                    result = runtime.call(0, "router", "login", {"accounts": [0, 1]},
                                          url="https://example.com/account", timeout=20)
                    assert [item[:2] for item in result] == [[0, "authenticated"], [1, "authenticated"]]
                    for account_id, _, cookies in result:
                        name = ("alice", "bob")[account_id]
                        assert next(cookie["value"] for cookie in cookies if cookie["name"] == "sid") == name
                        assert ("preference" in {cookie["name"] for cookie in cookies}) is (name == "alice")

    assert sum(method == "POST" for method, _, _ in requests) == 4
    assert all(not ("sid=alice" in cookies and "sid=bob" in cookies) for _, _, cookies in requests)
    with flow.sessions() as db:
        auth = DirectAuth(db)
        for account_id, name in enumerate(("alice", "bob")):
            cookies = auth.get_cookies(flow.request.apex_domain_id, account_id)
            assert next(cookie["value"] for cookie in cookies if cookie["name"] == "sid") == name


def test_auth_sdk_stages_commit_but_validation_restores_original_rows(flow):
    with flow.sessions.begin() as db:
        auth = DirectAuth(db)
        auth.set_credentials(flow.request.apex_domain_id, 0, username="alice", password="before")
        auth.set_cookies(flow.request.apex_domain_id, 0, [{"name": "sid", "value": "before", "domain": "example.com"}])

    source = flow.environment.snapshot.source
    (source / "router.py").write_text("def select(url, function_name, kwargs):\n    return None\n")
    (source / "lifecycle.py").write_text('''
from site_package_sdk import auth

def prepare():
    auth.set_credentials(APEX_ID, 0, username="alice", password="candidate")

def trial():
    assert auth.get_credentials(APEX_ID, 0)["password"] == "candidate"
    auth.set_cookies(APEX_ID, 0, [{"name": "sid", "value": "candidate", "domain": "example.com"}])
    auth.set_cookies(APEX_ID, 1, [])
    auth.delete_account(APEX_ID, 0)
'''.replace('APEX_ID', str(flow.request.apex_domain_id)))
    with closing(PackageRuntime(
        lambda package_id: flow.environment.snapshot,
        environment_factory=lambda source, runtime: flow.environment, startup_timeout=10,
    )) as runtime:
        report = runtime.validate(flow.environment.snapshot, deadline_monotonic=monotonic() + 20)
    assert report.sdk_calls["auth.set_credentials"] == 1
    with flow.sessions() as db:
        auth = DirectAuth(db)
        assert auth.get_credentials(flow.request.apex_domain_id, 0)["password"] == "before"
        assert auth.get_cookies(flow.request.apex_domain_id, 0)[0]["value"] == "before"
        assert [item["account_id"] for item in auth.list_accounts(flow.request.apex_domain_id)] == [0]

    with pytest.raises(RuntimeError, match="later failure"):
        with flow.operation(periodic=True)[0] as context:
            call = sdk(context)
            call("auth.set_credentials", flow.request.apex_domain_id, 0, username="alice", password="committed")
            with flow.sessions() as observer:
                assert DirectAuth(observer).get_credentials(flow.request.apex_domain_id, 0)["password"] == "committed"
            raise RuntimeError("later failure")
    with flow.sessions() as db:
        assert DirectAuth(db).get_credentials(flow.request.apex_domain_id, 0)["password"] == "committed"


def test_auth_does_not_commit_an_open_sql_business_transaction(flow):
    with flow.operation(periodic=True)[0] as context:
        call = sdk(context)
        call("db.begin")
        with pytest.raises(PackageContractError, match="SQL-only"):
            call("auth.set_cookies", flow.request.apex_domain_id, 0, [])
        call("db.rollback")
    with flow.sessions() as db:
        assert db.scalar(select(SiteAccount)) is None
