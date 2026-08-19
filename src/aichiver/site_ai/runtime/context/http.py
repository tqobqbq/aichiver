"""Trusted in-process HTTP adapter and exact cookie conversion."""

from __future__ import annotations

from collections.abc import Mapping
from http.cookiejar import Cookie

import httpx

from site_package_sdk import FetchRequest, FetchedResponse

from aichiver.url_identity import canonical_wire_url


class DirectHttpClient:
    """Ordinary in-process HTTP client with no package network boundary."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        follow_redirects: bool = True,
        trust_env: bool = True,
    ) -> None:
        self._owned = client is None
        self._client = client or httpx.Client(
            follow_redirects=follow_redirects,
            trust_env=trust_env,
        )

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        cookies: tuple[Mapping[str, object], ...] = (),
        timeout_seconds: float | None = None,
    ) -> FetchedResponse:
        fetch = FetchRequest(
            url=url,
            method="GET",
            headers={} if headers is None else headers,
            cookies=cookies,
            timeout_seconds=timeout_seconds,
        )
        requested = canonical_wire_url(fetch.url)
        request_kwargs: dict[str, object] = {}
        if fetch.timeout_seconds is not None:
            request_kwargs["timeout"] = float(fetch.timeout_seconds)
        request = self._client.build_request(
            "GET",
            requested,
            headers=dict(fetch.headers),
            cookies=_request_cookies(fetch.cookies, requested_url=requested),
            **request_kwargs,
        )
        response = self._client.send(request)
        return _fetched_response(
            response,
            requested_url=requested,
            method="GET",
            request_body=None,
            request_content_type=None,
        )

    def post(
        self,
        url: str,
        *,
        body: bytes,
        content_type: str | None = None,
        headers: Mapping[str, str] | None = None,
        cookies: tuple[Mapping[str, object], ...] = (),
        timeout_seconds: float | None = None,
    ) -> FetchedResponse:
        fetch = FetchRequest(
            url=url,
            method="POST",
            body=body,
            content_type=content_type,
            headers={} if headers is None else headers,
            cookies=cookies,
            timeout_seconds=timeout_seconds,
        )
        requested = canonical_wire_url(fetch.url)
        request_headers = {
            name: value
            for name, value in fetch.headers.items()
            if name.casefold() != "content-type"
        }
        if fetch.content_type is not None:
            request_headers["Content-Type"] = fetch.content_type
        request_kwargs: dict[str, object] = {}
        if fetch.timeout_seconds is not None:
            request_kwargs["timeout"] = float(fetch.timeout_seconds)
        request = self._client.build_request(
            "POST",
            requested,
            content=fetch.body,
            headers=request_headers,
            cookies=_request_cookies(fetch.cookies, requested_url=requested),
            **request_kwargs,
        )
        response = self._client.send(request)
        return _fetched_response(
            response,
            requested_url=requested,
            method="POST",
            request_body=fetch.body,
            request_content_type=fetch.content_type,
        )

    def close(self) -> None:
        if self._owned:
            self._client.close()

    def __enter__(self) -> DirectHttpClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        del exc_info
        self.close()


def _request_cookies(
    cookies: tuple[Mapping[str, object], ...],
    *,
    requested_url: str,
) -> httpx.Cookies:
    if type(cookies) is not tuple:
        raise TypeError("cookies must be a tuple")
    request_host = httpx.URL(requested_url).host
    if request_host is None:
        raise ValueError("cookie request URL has no host")
    result = httpx.Cookies()
    for index, item in enumerate(cookies):
        if not isinstance(item, Mapping):
            raise TypeError(f"cookie {index} must be a mapping")
        name = _cookie_text(item.get("name"), f"cookie {index} name")
        value = _cookie_text(
            item.get("value"),
            f"cookie {index} value",
            allow_empty=True,
        )
        raw_domain = item.get("domain")
        domain_specified = raw_domain not in {None, ""}
        domain = (
            request_host
            if not domain_specified
            else _cookie_text(raw_domain, f"cookie {index} domain").casefold()
        )
        if not _cookie_domain_matches(domain, request_host):
            continue
        path = _cookie_text(
            item.get("path", "/"),
            f"cookie {index} path",
        )
        if not path.startswith("/"):
            raise ValueError(f"cookie {index} path must start with /")
        secure = _cookie_boolean(item.get("secure", False), f"cookie {index} secure")
        http_only = _cookie_boolean(
            item.get("httpOnly", False),
            f"cookie {index} httpOnly",
        )
        same_site = item.get("sameSite")
        if same_site is not None:
            same_site = _cookie_text(same_site, f"cookie {index} sameSite")
            if same_site not in {"Strict", "Lax", "None"}:
                raise ValueError(f"cookie {index} sameSite is invalid")
        expires = _cookie_expires(item.get("expires"), index=index)
        rest: dict[str, object] = {}
        if http_only:
            rest["HttpOnly"] = None
        if same_site is not None:
            rest["SameSite"] = same_site
        result.jar.set_cookie(
            Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=domain_specified,
                domain_initial_dot=domain.startswith("."),
                path=path,
                path_specified=True,
                secure=secure,
                expires=expires,
                discard=expires is None,
                comment=None,
                comment_url=None,
                rest=rest,
                rfc2109=False,
            )
        )
    return result


def _cookie_domain_matches(domain: str, request_host: str) -> bool:
    if domain.startswith("."):
        suffix = domain[1:]
        return request_host == suffix or request_host.endswith(f".{suffix}")
    return request_host == domain


def _cookie_text(value: object, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{label} must be text")
    if (not allow_empty and not value) or len(value.encode("utf-8")) > 4_096:
        raise ValueError(f"{label} has an invalid length")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise ValueError(f"{label} contains control characters")
    return value


def _cookie_boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{label} must be a boolean")
    return value


def _cookie_expires(value: object, *, index: int) -> int | None:
    if value is None or value == -1:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"cookie {index} expires must be numeric or None")
    expires = int(value)
    if expires <= 0:
        raise ValueError(f"cookie {index} expires must be positive or -1")
    return expires


def _fetched_response(
    response: httpx.Response,
    *,
    requested_url: str,
    method: str,
    request_body: bytes | None,
    request_content_type: str | None,
) -> FetchedResponse:
    cookies = tuple(_response_cookie(cookie) for cookie in response.cookies.jar)
    return FetchedResponse(
        requested_url=requested_url,
        request_method=method,  # type: ignore[arg-type]
        request_body=request_body,
        request_content_type=request_content_type,
        body=response.content,
        status_code=response.status_code,
        content_type=response.headers.get("content-type"),
        final_url=canonical_wire_url(str(response.url)),
        headers=dict(response.headers),
        cookies=cookies,
    )


def _response_cookie(cookie: Cookie) -> dict[str, object]:
    value: dict[str, object] = {
        "name": cookie.name,
        "value": cookie.value,
        "domain": cookie.domain,
        "path": cookie.path,
        "secure": bool(cookie.secure),
        "httpOnly": cookie.has_nonstandard_attr("HttpOnly"),
    }
    if cookie.expires is not None:
        value["expires"] = cookie.expires
    same_site = cookie.get_nonstandard_attr("SameSite")
    if same_site is not None:
        value["sameSite"] = same_site
    return value


__all__ = ["DirectHttpClient"]
