"""HTTP requests using the host's shared transport and this call's cookies.

``get(url, ...)`` and ``post(url, body=bytes, content_type=..., ...)`` accept headers,
cookies, timeout_seconds and proxy_url/proxy_route; encode query parameters into the
URL (there is no ``params``, ``json`` or ``timeout`` keyword). The FetchedResponse
``body`` holds the original entity bytes without Content-Encoding decompression,
charset decoding or multipart normalization: call ``decoded_body()`` before parsing
and ``json.loads`` for JSON (there is no ``response.json()``). ContentDecodingError
means the declared compression is invalid; the original response can still be
archived. Browser responses contain derived DOM bytes.

FetchError keeps the transport cause, its class name in ``error_kind`` and
``partial_response``: None before response headers, otherwise the actual metadata and
all received raw bytes; a failed later redirect hop never substitutes an earlier
response. Quota deferral and cancellation are not FetchErrors.

``proxy_route="NAME"`` selects a configured route; ``proxy_route="direct"`` or no
proxy option connects directly without environment proxies; proxy_route and proxy_url
are mutually exclusive. Runtime packages select configured route names rather than
hardcoding deployment proxy endpoints in their source.

``get_cookies(*, proxy_url=None, proxy_route=None) -> list[dict]`` returns the
current task's complete active session for that proxy, including redirect cookies.
``set_cookies(cookies, *, proxy_url=None, proxy_route=None) -> None`` replaces that
entire jar; [] clears it. Neither function sends a request or persists data. Restore
one account with set_cookies before its requests, then explicitly save get_cookies
afterwards. All steps must run in the same task with the same proxy selection;
async child tasks have separate sessions. Both functions also provide ``.aio(...)``.

Cookie dictionaries require name, value and domain; path defaults to "/". Optional
secure, httpOnly and hostOnly are booleans; sameSite is "Strict", "Lax" or "None";
expires is Unix seconds (None or -1 means a session cookie). hostOnly defaults to
true for domain="example.com" and false for domain=".example.com"; snapshots include
it explicitly. Expired cookies are omitted. Unlike get_cookies, response.cookies
contains only the final response's Set-Cookie values and must not replace a saved
session. get/post's cookies= is a per-request overlay, not a saved-session restore.

Every request respects the shared per-apex rate limit. Inside process_url a denial
raises RateLimitDeferred at once; other entries first wait interruptibly when the delay
fits the deadline. ``retry_after_seconds`` gives the delay. ``get_rate_limit(hostname)``
reports the policy, its windows with usage and the request costs (document or
extensionless 10, known static asset 1); ``set_rate_limit(hostname, windows)`` sets
``(duration_seconds, capacity)`` windows, each with a unique positive duration and a
capacity of at least 10, and None restores the defaults. Set it idempotently in
prepare(): the change commits with its stage and affects later requests, and repeating
a setting does not reset usage. Subdomains share their apex's policy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx

from .rpc import expose

if TYPE_CHECKING:
    from .state import FetchedResponse


class FetchError(httpx.TransportError):
    """Transport failure with the current response's received raw entity bytes.

    ``partial_response`` is None until response headers arrive. Its body may be
    empty when the transport failed before receiving any entity bytes. ``cause``
    and ``error_kind`` retain the original exception and its class name.
    """

    def __init__(
        self, cause: httpx.TransportError, *, partial_response: FetchedResponse | None = None,
    ) -> None:
        self.cause = cause
        self.error_kind = type(cause).__name__
        self.partial_response = partial_response
        self.__cause__ = cause
        super().__init__(str(cause))
        try:
            self.request = cause.request
        except RuntimeError:
            pass  # HTTPX exceptions constructed before a request have no request.

    def __reduce__(self):
        return type(self), (self.cause,), self.__dict__


get = expose("http.get")
post = expose("http.post")
get_cookies = expose("http.get_cookies")
set_cookies = expose("http.set_cookies")
get_rate_limit = expose("http.get_rate_limit")
set_rate_limit = expose("http.set_rate_limit")

__all__ = [
    "FetchError", "get", "post", "get_cookies", "set_cookies", "get_rate_limit",
    "set_rate_limit",
]
