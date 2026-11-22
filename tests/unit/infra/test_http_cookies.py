from __future__ import annotations

import time

import httpx
import pytest

from aichiver.infra.http import DirectHttpClient


def _response(status=200, *, headers=()):
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(b""))


def _cookie(name, value, **options):
    return {"name": name, "value": value, "domain": "example.com", **options}


def _sent(request):
    return set(request.headers.get("cookie", "").split("; ")) - {""}


def test_snapshot_keeps_existing_and_redirect_cookies_and_applies_updates_and_deletions():
    observed = []

    def respond(request):
        observed.append(_sent(request))
        if request.url.path == "/login":
            return _response(302, headers=[
                ("Location", "/member"),
                ("Set-Cookie", "sid=new; Path=/; HttpOnly; SameSite=Lax"),
                ("Set-Cookie", "redirect=yes; Path=/; Secure"),
                ("Set-Cookie", "remove=; Path=/; Max-Age=0"),
            ])
        return _response(headers=[("Set-Cookie", "final=yes; Path=/")])

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            client.set_cookies([
                _cookie("sid", "old"), _cookie("keep", "yes"),
                _cookie("remove", "old"), _cookie("expired", "no", expires=1),
            ])
            response = client.post("https://example.com/login", body=b"credentials")
            snapshot = client.get_cookies()
            assert {item["name"] for item in response.cookies} == {"final"}
            assert {item["name"]: item["value"] for item in snapshot} == {
                "sid": "new", "keep": "yes", "redirect": "yes", "final": "yes",
            }
            assert next(item for item in snapshot if item["name"] == "sid") == {
                "name": "sid", "value": "new", "domain": "example.com", "path": "/",
                "httpOnly": True, "secure": False, "hostOnly": True, "sameSite": "Lax",
            }
            snapshot[0]["value"] = "detached"
            assert all(item["value"] != "detached" for item in client.get_cookies())
        assert not raw.cookies

    assert observed == [
        {"sid=old", "keep=yes", "remove=old"},
        {"sid=new", "keep=yes", "redirect=yes"},
    ]


def test_round_trip_preserves_host_only_domain_path_and_secure_scope():
    observed = []

    def respond(request):
        observed.append(_sent(request))
        if request.url.path == "/start":
            return _response(302, headers=[
                ("Location", "https://sub.example.com/private/next"),
                ("Set-Cookie", "received_host=only; Path=/"),
                ("Set-Cookie", "received_domain=wide; Domain=example.com; Path=/"),
            ])
        return _response()

    expires = int(time.time()) + 3600
    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            client.set_cookies([
                _cookie("host", "only"),
                _cookie("domain", "wide", hostOnly=False),
                _cookie("private", "yes", path="/private", domain=".example.com"),
                _cookie("secure", "yes", secure=True, domain=".example.com", expires=expires),
                _cookie("other", "no", domain="other.example"),
            ])
            client.get("https://example.com/start")
            snapshot = client.get_cookies()
            assert next(item for item in snapshot if item["name"] == "domain")["domain"] == ".example.com"
            assert next(item for item in snapshot if item["name"] == "secure")["expires"] == expires
            client.set_cookies(snapshot)
            assert client.get_cookies() == snapshot
            client.get("http://sub.example.com/public")
            client.get("https://example.com/private/page")
            client.get("https://other.example/")

    assert observed == [
        {"host=only", "domain=wide", "secure=yes"},
        {"domain=wide", "private=yes", "secure=yes", "received_domain=wide"},
        {"domain=wide", "received_domain=wide"},
        {"host=only", "domain=wide", "private=yes", "secure=yes", "received_host=only", "received_domain=wide"},
        {"other=no"},
    ]


def test_account_replacement_and_nested_operations_do_not_share_cookies():
    observed = []

    def respond(request):
        observed.append(_sent(request))
        return _response(headers=[("Set-Cookie", "learned=current; Path=/")])

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        client = DirectHttpClient(raw)
        with client.operation(None):
            client.set_cookies([_cookie("account", "alice")])
            client.get("https://example.com/")
            with client.operation(None):
                assert client.get_cookies() == []
                client.set_cookies([_cookie("account", "child")])
            assert client.get_cookies()[0]["value"] == "alice"
            client.set_cookies([_cookie("account", "bob")])
            client.get("https://example.com/")
            client.set_cookies([])
            client.get("https://example.com/")
        with client.operation(None):
            assert client.get_cookies() == []
    assert observed == [{"account=alice"}, {"account=bob"}, set()]


def test_proxy_aliases_share_one_cookie_session_and_other_routes_are_isolated(monkeypatch):
    client_type = httpx.Client
    observed = []

    def respond(request):
        observed.append(_sent(request))
        return _response()

    def proxy_client(**kwargs):
        if "proxy" in kwargs:
            kwargs.pop("proxy")
            kwargs["transport"] = httpx.MockTransport(respond)
        return client_type(**kwargs)

    with client_type(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw, proxy_routes={"relay": "http://proxy.example:8080"}) as client:
            monkeypatch.setattr(httpx, "Client", proxy_client)
            with client.operation(None):
                client.set_cookies([_cookie("route", "default")])
                client.set_cookies([_cookie("route", "relay")], proxy_route="relay")
                client.set_cookies([_cookie("route", "direct")], proxy_route="direct")
                assert observed == []
                assert client.get_cookies(proxy_url="http://proxy.example:8080")[0]["value"] == "relay"
                client.get("https://example.com/")
                client.get("https://example.com/", proxy_url="http://proxy.example:8080")
                client.get("https://example.com/", proxy_route="direct")
                client.set_cookies([], proxy_route="relay")
                assert client.get_cookies(proxy_url="http://proxy.example:8080") == []
                assert client.get_cookies()[0]["value"] == "default"
                assert client.get_cookies(proxy_route="direct")[0]["value"] == "direct"
                client.set_cookies([], proxy_route="direct")
                assert client.get_cookies(proxy_route="direct") == []
                assert client.get_cookies()[0]["value"] == "default"
    assert observed == [{"route=default"}, {"route=relay"}, {"route=direct"}]


def test_cookie_access_requires_operation_and_valid_replacement_is_atomic(monkeypatch):
    def no_request(_request):
        pytest.fail("cookie access must not send requests")

    with httpx.Client(transport=httpx.MockTransport(no_request)) as raw:
        client = DirectHttpClient(raw)
        with pytest.raises(RuntimeError, match="active operation"):
            client.set_cookies([])
        with pytest.raises(RuntimeError, match="active operation"):
            client.get_cookies()
        with client.operation(None):
            client.set_cookies([_cookie("kept", "yes")])
            with pytest.raises(ValueError, match="domain is required"):
                client.set_cookies([_cookie("new", "no"), {"name": "missing_domain", "value": "no"}])
            assert [item["name"] for item in client.get_cookies()] == ["kept"]
            expires = int(time.time()) + 10
            client.set_cookies([_cookie("later", "gone", expires=expires)])
            monkeypatch.setattr("http.cookiejar.time.time", lambda: expires + 1)
            assert client.get_cookies() == []


@pytest.mark.parametrize("use_owner_header", [False, True])
def test_explicit_cookie_header_is_honored_initially_and_not_replayed_on_redirect(use_owner_header):
    observed = []

    def respond(request):
        observed.append(_sent(request))
        if request.url.host == "example.com":
            return _response(302, headers={"Location": "https://sub.example.com/"})
        return _response()

    manual = {"Cookie": "manual=secret"}
    with httpx.Client(
        transport=httpx.MockTransport(respond), follow_redirects=True,
        headers=manual if use_owner_header else {},
    ) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            client.set_cookies([_cookie("host", "only"), _cookie("domain", "wide", domain=".example.com")])
            client.get("https://example.com/", headers={} if use_owner_header else manual)
    assert observed == [{"manual=secret"}, {"domain=wide"}]


def test_per_request_cookie_overlay_obeys_host_only_scope_without_persisting():
    observed = []

    def respond(request):
        observed.append(_sent(request))
        if request.url.path == "/start":
            return _response(302, headers={"Location": "https://sub.example.com/"})
        return _response()

    with httpx.Client(transport=httpx.MockTransport(respond), follow_redirects=True) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            client.get("https://example.com/start", cookies=({"name": "once", "value": "yes"},))
            assert client.get_cookies() == []
    assert observed == [{"once=yes"}, set()]


@pytest.mark.parametrize("same_site, expected", [("lax", "Lax"), ("STRICT", "Strict"), ("invalid", None)])
def test_response_cookie_attributes_round_trip_case_insensitively(same_site, expected):
    def respond(_request):
        return _response(headers={"Set-Cookie": f"sid=ok; Path=/; hTtPoNlY; sAmEsItE={same_site}"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as raw:
        with DirectHttpClient(raw).operation(None) as client:
            client.get("https://example.com/")
            snapshot = client.get_cookies()
            assert snapshot[0]["httpOnly"] is True
            assert snapshot[0].get("sameSite") == expected
            client.set_cookies(snapshot)
            assert client.get_cookies() == snapshot
