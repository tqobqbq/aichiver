"""For package HTTP use `from site_package_sdk import http`. For async use
`from site_package_sdk.aio import http` and await the same calls.
- http.get(url, params=query) and http.post(url, json=payload) return FetchedResponse
  (raw .body, .decoded_body()). With a solver they return HttpResult.
- http.request(method, url, **kwargs) or http.request(fetch_request, **kwargs)
  always returns HttpResult. Archive .original for GET/POST only. Read .response
  for decoded or solver-replaced requests.Response. HEAD, OPTIONS, PUT, PATCH
  and DELETE are package-only.
- All three support HTTPX options including params, json, data, files, content,
  headers, cookies, auth and timeout. Defaults include Aichiver headers, task
  cookies, direct transport and automatic redirects. Override headers by name.
  Choose proxy_route or proxy_url for a proxy.
- Before each request (including first and cross-domain), the host waits an
  independent 3–15 s power-law delay then checks shared per-apex PG quota.
  delay_seconds accepts seconds or a sampler. Zero still checks quota.
  Let RateLimitDeferred propagate.
- solver=None flags whole-page verification in challenge_provider without opening
  a browser or retrying. Pass solver=aisolver.Solver({detect: [action]}) for
  package rules. Use SDK HTTP for follow-ups too.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

import aisolver
import httpx
import requests

from .rpc import RemoteFunction, expose
from .state import FetchedResponse


@dataclass(slots=True)
class HttpResult:
    """Archive original for GET/POST. Read response for the decoded or solver-supplied requests.Response."""

    original: FetchedResponse
    _response: requests.Response | None = field(default=None, repr=False)

    @property
    def response(self) -> requests.Response:
        # Only the raw capture crosses RPC. A caller that just archives it never
        # pays for a second, decoded copy of a potentially large response.
        if self._response is None:
            self._response = _buffered_response(self.original)
        return self._response


def _buffered_response(original: FetchedResponse, *, body: bytes | None = None) -> requests.Response:
    """Adapt captured bytes for aisolver without a session or another send."""
    response = requests.Response()
    response.status_code = original.status_code
    response.url = original.final_url
    response.headers.update(original.headers)
    if original.content_type:
        response.headers.setdefault("Content-Type", original.content_type)
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    response.elapsed = timedelta(microseconds=original.elapsed_ns // 1000)
    response.request = requests.PreparedRequest()
    response.request.method = original.request_method
    response.request.url = original.requested_url
    response.request.body = original.request_body
    response.request.prepare_headers(
        {"Content-Type": original.request_content_type} if original.request_content_type else {}
    )
    response._content = original.decoded_body() if body is None else body
    response._content_consumed = True
    return response


def _options(kwargs):
    # Package functions, including closures, must stay in the calling Cell.
    if callable(delay := kwargs.get("delay_seconds")):
        kwargs["delay_seconds"] = delay()
    return kwargs


class _HttpCall(RemoteFunction):
    """Run optional package callbacks on the response from a single host call."""

    def __call__(self, *args, solver: aisolver.Solver | None = None, **kwargs):
        value = super().__call__(*args, **_options(kwargs))
        if solver is None:
            return value
        result = value if isinstance(value, HttpResult) else HttpResult(value)
        return HttpResult(result.original, solver.solve(result.response))

    async def aio(self, *args, solver: aisolver.Solver | None = None, **kwargs):
        value = await super().aio(*args, **_options(kwargs))
        if solver is None:
            return value
        result = value if isinstance(value, HttpResult) else HttpResult(value)
        return HttpResult(result.original, await solver.asolve(result.response))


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


_REQUEST_HELP = """Use result = http.request("GET", url, **kwargs) or http.request(template, **kwargs).
Use a site_package_sdk.FetchRequest or ProcessUrlRequest template (GET by default,
also accepts POST). Explicit options override its values for this call. get/post
share the same keyword options. The host uses HTTPX Client.build_request and
send. Pass serializable options. The host controls streaming.

Query and body
- params={"page": 2} or a list of pairs replaces the URL query. Omit to keep it.
- GET and HEAD take no body or content_type. Other methods default to empty.
  Choose json=payload, data={"q": "term"} for a form, files={"file": ("sample.txt",
  raw_bytes)} for multipart (may include data), or content=raw_bytes (alias body=).
  HTTPX sets the media type for JSON, forms and multipart. Use
  content_type="text/plain" for an explicit type.

Transport
- headers={"Accept": "application/json"} replaces only matching names, ignoring
  case. Others inherit http_defaults.headers. No auth by default. Basic auth
  accepts auth=(user, password). cookies={"sid": value} or cookie records
  overlay this request. The host retains session cookies per task and route.
- Choose proxy_route=name or proxy_url=url. Omission and proxy_route="direct"
  both ignore environment proxies and have separate cookie jars.
- timeout=15, timeout=httpx.Timeout(15, connect=5) or timeout_seconds=15 overrides
  http_defaults.timeout_seconds_per_phase. None uses the host timeout. Remaining
  task time caps each phase. Redirects (follow_redirects=True) reuse the
  reservation. extensions takes an HTTPX dict.
- delay_seconds=10 or delay_seconds=lambda: 10 overrides the default density
  proportional to t**-1.2 on [3, 15]. A synchronous sampler runs once in the
  package and returns finite nonnegative seconds. Concurrent waits can overlap.
  PG rechecks reuse the delay. Both waits count against the task deadline.
- http_defaults.apex_windows lists [seconds, capacity in points]. All windows
  must cover the URL's cost. Unknown extensions count as documents. Use
  http.get_rate_limit(hostname) for effective windows and remaining points.

Results and failures
- Set original = result.original. Check original.skip_reason before processing a
  possibly partial body. For GET/POST use archive.store(original). Read
  original.decoded_body() or result.response.json(). ContentDecodingError leaves
  raw original.body intact.
- HTTP errors return responses. original.challenge_provider is a provider name
  or None. Status 429 or 503 alone does not identify a challenge. The default
  fetch hook records whole-page verification as permission_denied even on 200.
- FetchError.partial_response holds a partial FetchedResponse (None before
  headers). RedirectLimitError.partial_response holds the last redirect.
  Pass this evidence to archive.stage_failure for handled GET/POST failures.
- If the delay cannot fit, RateLimitDeferred precedes charging. On quota denial
  process_url and periodic defer immediately. Other calls wait and recheck
  only within a finite remaining deadline. Admitted requests cost points even
  on failure. Business rollback keeps reservations and domain registrations.

Optional rules
- Omit solver for passive detection. Solver() includes manual browser handoff.
  Supply explicit rules to replace it, or start empty with s = Solver([]).
  rule = s.add_rule(detect, [action]) appends. s.insert_rule(0, detect, [action])
  prepends. s.remove_rule(rule) removes a returned rule.
- Detectors and actions receive a requests.Response. Each detector returns bool.
  Only the first matching rule runs. An action returns None to try the next
  action or a requests.Response to restart detection. Processing returns the
  current response on no match, exhausted actions or max_rounds (default 5
  replacements, None for unlimited). Async calls accept async callbacks too.
  Each follow-up has its own .original. A replacement leaves the first one intact.

```python
from aisolver import Solver
from site_package_sdk import http

def read_index(url, index_url):
    def detect(reply):
        return reply.status_code == 200 and reply.headers.get("X-Index") == "v2"

    def follow(reply):
        return http.request("GET", index_url, params={"page": 1}).response

    return http.get(url, solver=Solver({detect: [follow]}, max_rounds=1))
```
"""

_SHORTCUT_HELP = """Without solver, archive the returned FetchedResponse directly.
With solver, archive result.original. Let RateLimitDeferred propagate from
scheduled calls. See --api http.request for shared options, errors and rules."""
request = _HttpCall("http.request", doc=_REQUEST_HELP)
get = _HttpCall("http.get", doc="GET with optional params= and no body. " + _SHORTCUT_HELP)
post = _HttpCall("http.post", doc="POST with json=, data=, files= or content=. " + _SHORTCUT_HELP)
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
    "FetchError",
    "HttpResult",
    "RedirectLimitError",
    "get",
    "get_cookies",
    "get_rate_limit",
    "post",
    "request",
    "set_cookies",
    "set_rate_limit",
]
