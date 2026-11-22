"""HTTP requests use the host's shared transport and the current task's cookies.
Select a configured proxy_route name; "direct" or no proxy connects without environment
proxies. proxy_route and proxy_url are mutually exclusive; do not hardcode deployment
proxy endpoints. Cookie sessions are separate for each task and proxy selection;
"direct" has its own session, separate from requests that omit proxy options.
Each outbound target resolves its own apex ID for the shared quota. Missing domain
identities and quota charges commit independently of the caller's business transaction;
validation rollback does not undo them. Rate-limit policy changes still belong to the
caller and become visible to network reservations only after commit.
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


class RedirectLimitError(httpx.TooManyRedirects):
    """Redirect limit reached, with the last response actually received.

    ``request`` is the next, unsent redirect request. ``partial_response`` keeps
    the original acquisition identity and the last hop's headers and read bytes.
    Redirect bodies are not read, so an empty body does not prove an empty entity.
    """

    def __init__(self, request: httpx.Request, partial_response: FetchedResponse) -> None:
        super().__init__("Exceeded maximum allowed redirects.", request=request)
        self.partial_response = partial_response

    def __reduce__(self):
        return type(self), (self.request, self.partial_response), self.__dict__


_REQUEST_HELP = """Encode query parameters in the URL; there are no params/json/timeout keywords.
The response retains raw entity bytes: archive before decoding, then use decoded_body()
and an explicit charset/JSON parser. There is no response.json(). Invalid compression
raises ContentDecodingError when decoding, leaving the original response archivable.
cookies= overlays this request; use set_cookies to restore a complete session.
FetchError carries error_kind (the transport cause's class name) and partial_response:
None before headers, otherwise actual metadata and all received raw bytes for the failed
hop. RedirectLimitError (a TooManyRedirects subtype, not a TransportError) carries
partial_response for the last received redirect; its request is the next unsent hop.
Intermediate bodies are not read. Pass this actual response when staging a handled
failure; do not substitute None or a historical Capture. The default pipeline returns
failed with reason_code=too_many_redirects after preserving this failure observation.
Quota deferral and cancellation are separate. A per-apex quota denial inside
process_url and periodic tasks raise RateLimitDeferred immediately; other entries wait
interruptibly if the delay fits the deadline. Its retry_after_seconds gives the delay.
If it escapes process_url or a periodic task, the host returns the corresponding
deferred result to the caller without pausing the package or requesting script repair.
"""
get = expose("http.get", doc="Fetch a GET response.\n\n" + _REQUEST_HELP)
post = expose("http.post", doc="Send body=bytes with its content_type and fetch a POST response.\n\n" + _REQUEST_HELP)
get_cookies = expose("http.get_cookies", doc="""Return the complete active cookie snapshot, including redirects.
No request or persistence occurs. Restore with set_cookies before the account's requests
and persist this snapshot afterwards, in the same task and proxy session. Expired cookies
are omitted. FetchedResponse.cookies contains only the final response's Set-Cookie values
and cannot replace this snapshot. See --api http.set_cookies for the cookie format.
""")
set_cookies = expose("http.set_cookies", doc="""Replace the entire active cookie jar; [] clears it. No request or persistence occurs.
Cookies require name, value and domain; path defaults to "/". Optional secure, httpOnly
and hostOnly are booleans; sameSite is "Strict", "Lax" or "None"; expires is Unix seconds
(None or -1 means a session cookie). hostOnly defaults to true for domain="example.com"
and false for domain=".example.com"; snapshots include it explicitly. Expired cookies
are omitted. Keep restoration, requests and saving in the same task and proxy session.
""")
get_rate_limit = expose("http.get_rate_limit")
set_rate_limit = expose("http.set_rate_limit")

__all__ = [
    "FetchError", "RedirectLimitError", "get", "post", "get_cookies", "set_cookies", "get_rate_limit",
    "set_rate_limit",
]
