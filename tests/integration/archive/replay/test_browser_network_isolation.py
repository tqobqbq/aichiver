from __future__ import annotations

import contextlib
import os
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import urlsplit

import pytest

from aichiver.api.render_sandbox import sandbox_headers
from aichiver.api.replay import _wrapper_response
from aichiver.archive.replay.rewriter import (
    rewrite_replay_css,
    rewrite_replay_html,
    rewrite_replay_javascript,
    rewrite_srcset,
)


pytestmark = pytest.mark.integration

_TIMESTAMP = 1_700_000_000
_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
    b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
)


@dataclass(frozen=True, slots=True)
class _RequestRecord:
    method: str
    target: str
    body: bytes
    destination: str


@dataclass(slots=True)
class _Scenario:
    app_origin: str = ""
    replay_origin: str = ""
    live_origin: str = ""
    archive_requests: list[_RequestRecord] = field(default_factory=list)
    live_requests: list[_RequestRecord] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record_archive(self, request: _RequestRecord) -> None:
        with self.lock:
            self.archive_requests.append(request)

    def record_live(self, request: _RequestRecord) -> None:
        with self.lock:
            self.live_requests.append(request)

    def archive_snapshot(self) -> list[_RequestRecord]:
        with self.lock:
            return list(self.archive_requests)

    def live_snapshot(self) -> list[_RequestRecord]:
        with self.lock:
            return list(self.live_requests)


class _RecordingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, responder: Callable[[BaseHTTPRequestHandler], None]) -> None:
        self.responder = responder
        self.connection_count = 0
        self._connection_lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def origin(self) -> str:
        host, port = self.server_address
        return f"http://{host}:{port}"

    def get_request(self):  # type: ignore[no-untyped-def]
        request = super().get_request()
        with self._connection_lock:
            self.connection_count += 1
        return request


class _Handler(BaseHTTPRequestHandler):
    server: _RecordingHTTPServer

    def do_GET(self) -> None:
        self.server.responder(self)

    def do_POST(self) -> None:
        self.server.responder(self)

    def do_OPTIONS(self) -> None:
        self.server.responder(self)

    def log_message(self, _format: str, *_args: object) -> None:
        return


@contextlib.contextmanager
def _serve(responder: Callable[[BaseHTTPRequestHandler], None]):
    server = _RecordingHTTPServer(responder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request_record(request: BaseHTTPRequestHandler, *, target: str | None = None) -> _RequestRecord:
    length = int(request.headers.get("Content-Length", "0"))
    return _RequestRecord(
        method=request.command,
        target=target if target is not None else request.path,
        body=request.rfile.read(length) if length else b"",
        destination=request.headers.get("Sec-Fetch-Dest", ""),
    )


def _respond(
    request: BaseHTTPRequestHandler,
    body: bytes = b"",
    *,
    status: int = 200,
    content_type: str = "text/plain; charset=utf-8",
    headers: dict[str, str] | None = None,
) -> None:
    request.send_response(status)
    for name, value in {"Cache-Control": "no-store", **(headers or {})}.items():
        request.send_header(name, value)
    request.send_header("Content-Type", content_type)
    request.send_header("Content-Length", str(len(body)))
    request.end_headers()
    if body:
        request.wfile.write(body)


def _live_responder(scenario: _Scenario) -> Callable[[BaseHTTPRequestHandler], None]:
    def respond(request: BaseHTTPRequestHandler) -> None:
        scenario.record_live(_request_record(request))
        _respond(request, b"LIVE NETWORK LEAK")

    return respond


def _archive_responder(scenario: _Scenario) -> Callable[[BaseHTTPRequestHandler], None]:
    """Serve the wrapper and its payloads from one address, as the application does."""
    prefix = f"/replay/render/{_TIMESTAMP}/"

    def respond(request: BaseHTTPRequestHandler) -> None:
        if request.path == "/open":
            response = _wrapper_response(
                f"{scenario.replay_origin}/render/{_TIMESTAMP}/{scenario.live_origin}/page.html",
                f"{scenario.live_origin}/page.html",
            )
            request.send_response(response.status_code)
            for name, value in response.headers.items():
                request.send_header(name, value)
            request.end_headers()
            request.wfile.write(response.body)
            return
        if not request.path.startswith(prefix):
            _respond(request, status=404)
            return
        if request.command == "OPTIONS":
            # The application's preflight reply for archive payload paths.
            _respond(request, b"{}", content_type="application/json", headers={
                "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": request.headers.get("Access-Control-Request-Headers", "content-type"),
                "Access-Control-Max-Age": "600",
            })
            return
        original_url = request.path[len(prefix) :]
        record = _request_record(request, target=original_url)
        scenario.record_archive(record)
        original_path = urlsplit(original_url).path
        headers = sandbox_headers(scenario.app_origin, forms=True)

        if original_path == "/page.html":
            source = _archived_page(scenario.live_origin)
            body = rewrite_replay_html(
                source,
                base_url=f"{scenario.live_origin}/page.html",
                parent_timestamp=_TIMESTAMP,
                replay_origin=scenario.replay_origin,
            ).encode()
            _respond(request, body, content_type="text/html; charset=utf-8", headers=headers)
            return
        if original_path == "/early.js":
            _respond(
                request,
                b"window.__earlyArchiveScriptRan = true;",
                content_type="text/javascript; charset=utf-8",
                headers=headers,
            )
            return
        if original_path == "/module.js":
            source = rewrite_replay_javascript(
                f"import {{ value }} from {f'{scenario.live_origin}/module-dependency.js'!r}; "
                "window.__moduleArchiveScriptRan = value;",
                base_url=f"{scenario.live_origin}/module.js",
                parent_timestamp=_TIMESTAMP,
                replay_origin=scenario.replay_origin,
            )
            _respond(request, source.encode(), content_type="text/javascript; charset=utf-8", headers=headers)
            return
        if original_path == "/module-dependency.js":
            _respond(
                request,
                b"export const value = true;",
                content_type="text/javascript; charset=utf-8",
                headers=headers,
            )
            return
        if original_path == "/inline-module-dependency.js":
            _respond(
                request,
                b"export const value = true;",
                content_type="text/javascript; charset=utf-8",
                headers=headers,
            )
            return
        if original_path == "/early.css":
            body = rewrite_replay_css(
                f"body {{ background-image: url('{scenario.live_origin}/static-css.png'); }}",
                base_url=f"{scenario.live_origin}/early.css",
                parent_timestamp=_TIMESTAMP,
                replay_origin=scenario.replay_origin,
            ).encode()
            _respond(request, body, content_type="text/css; charset=utf-8", headers=headers)
            return
        if original_path.endswith(".png"):
            _respond(request, _GIF, content_type="image/gif", headers=headers)
            return
        if original_path in {"/form-get", "/form-post", "/navigation", "/static-frame.html"}:
            _respond(request, b"<!doctype html><title>Archived navigation</title>", content_type="text/html", headers=headers)
            return
        if original_path == "/beacon":
            _respond(request, status=204, headers=headers)
            return
        _respond(request, b"archived", headers=headers)

    return respond


def _archived_page(live_origin: str) -> str:
    return f"""<!doctype html>
<html><head>
<link rel="preconnect" href="{live_origin}">
<link rel="stylesheet" href="{live_origin}/early.css">
<script src="{live_origin}/early.js"></script>
<script type="module" src="{live_origin}/module.js"></script>
<script type="module">
import {{ value }} from {f'{live_origin}/inline-module-dependency.js'!r};
window.__inlineModuleArchiveScriptRan = value;
</script>
</head><body>
<img id="static-image" src="{live_origin}/static.png">
<img id="static-srcset" srcset="{live_origin}/static-srcset,crop.png 1x">
<iframe id="static-frame" src="{live_origin}/static-frame.html"></iframe>
</body></html>"""


def _exercise_dynamic_surfaces(frame, live_origin: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return frame.evaluate(
        """async (live) => {
          const waitForImage = (configure) => new Promise((resolve) => {
            const image = new Image();
            image.onload = () => resolve(true);
            image.onerror = () => resolve(false);
            configure(image);
            document.body.append(image);
          });
          const imageResults = await Promise.all([
            waitForImage((image) => { image.src = live + '/dynamic-src.png'; }),
            waitForImage((image) => { image.srcset = live + '/dynamic-srcset,crop.png 1x'; }),
            waitForImage((image) => { image.setAttribute('src', live + '/dynamic-attribute.png'); })
          ]);

          const styleProperty = document.createElement('div');
          styleProperty.style.cssText = 'height: 2px; width: 2px';
          styleProperty.style.backgroundImage = `url(${live}/dynamic-style-property.png)`;
          document.body.append(styleProperty);
          const styleAttribute = document.createElement('div');
          styleAttribute.setAttribute('style', `height:2px;width:2px;background-image:url(${live}/dynamic-style-attribute.png)`);
          document.body.append(styleAttribute);
          const styleRule = document.createElement('style');
          document.head.append(styleRule);
          styleRule.sheet.insertRule(`.archive-rule { background-image: url(${live}/dynamic-style-rule.png) }`);
          const styledByRule = document.createElement('div');
          styledByRule.className = 'archive-rule';
          styledByRule.style.cssText = 'height: 2px; width: 2px';
          document.body.append(styledByRule);

          const fetchText = await fetch(live + '/fetch-get').then((response) => response.text());
          const fetchPostText = await fetch(new Request(live + '/fetch-post', {
            method: 'POST', headers: {'Content-Type': 'text/plain'}, body: 'fetch-post-body'
          })).then((response) => response.text());
          const relativeRequest = new Request('/request-relative', {
            method: 'POST', headers: {'X-Archive-Test': 'first'}, body: 'request-body'
          });
          const relativeRequestBody = await relativeRequest.clone().text();
          const overriddenRequest = new Request(relativeRequest, {
            headers: {'X-Archive-Test': 'overridden', 'Content-Type': 'text/plain'}
          });
          const overriddenRequestBody = await overriddenRequest.clone().text();
          const requestText = await fetch(overriddenRequest).then((response) => response.text());
          const xhrText = await new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.open('POST', live + '/xhr-post');
            xhr.setRequestHeader('Content-Type', 'text/plain');
            xhr.onload = () => resolve(xhr.responseText);
            xhr.onerror = () => reject(new Error('XHR failed'));
            xhr.send('xhr-post-body');
          });
          const beaconAccepted = navigator.sendBeacon(live + '/beacon', 'beacon-body');

          const submitForm = (method, path, value) => {
            const target = document.createElement('iframe');
            target.name = 'archive-form-' + method.toLowerCase();
            document.body.append(target);
            const form = document.createElement('form');
            form.method = method;
            form.target = target.name;
            form.action = live + path;
            const field = document.createElement('input');
            field.name = 'value';
            field.value = value;
            form.append(field);
            document.body.append(form);
            form.requestSubmit();
          };
          submitForm('GET', '/form-get', 'get value');
          submitForm('POST', '/form-post', 'post value');

          const navigationTarget = document.createElement('iframe');
          navigationTarget.name = 'archive-navigation';
          document.body.append(navigationTarget);
          const link = document.createElement('a');
          link.href = live + '/navigation';
          link.target = navigationTarget.name;
          document.body.append(link);
          link.click();

          // An opaque origin cannot start a worker from an archive URL; it must fail without a request.
          const workerStarts = (create) => new Promise((resolve) => {
            try {
              const worker = create();
              (worker.port || worker).onmessage = () => resolve(true);
              worker.onerror = () => resolve(false);
              setTimeout(() => resolve(false), 1000);
            } catch (_) { resolve(false); }
          });
          const workerStarted = await workerStarts(() => new Worker(live + '/worker.js'));
          const sharedWorkerStarted = typeof SharedWorker === 'function'
            && await workerStarts(() => new SharedWorker(live + '/shared-worker.js'));

          const unsupported = {};
          const rejects = async (name, operation) => {
            try { await operation(); unsupported[name] = 'allowed'; }
            catch (error) { unsupported[name] = error.name; }
          };
          if (typeof WebSocket === 'function') await rejects('WebSocket', () => new WebSocket(live.replace('http:', 'ws:') + '/socket'));
          if (typeof EventSource === 'function') await rejects('EventSource', () => new EventSource(live + '/events'));
          if (typeof RTCPeerConnection === 'function') await rejects('RTCPeerConnection', () => new RTCPeerConnection());
          let serviceWorker = null;
          try { serviceWorker = navigator.serviceWorker; } catch (_) {}  // Chromium: unreadable in a sandbox
          if (serviceWorker) await rejects('ServiceWorker', () => serviceWorker.register(live + '/service-worker.js'));
          await rejects('DELETE', () => fetch(live + '/delete', {method: 'DELETE'}));

          const popup = window.open(live + '/popup');
          if (popup) popup.close();

          const locationFrame = document.createElement('iframe');
          document.body.append(locationFrame);
          let locationError = null;
          try { locationFrame.contentWindow.location.assign(live + '/location-navigation'); }
          catch (error) { locationError = error.name; }

          return {
            earlyScript: window.__earlyArchiveScriptRan === true,
            moduleScript: window.__moduleArchiveScriptRan === true,
            inlineModuleScript: window.__inlineModuleArchiveScriptRan === true,
            imageResults, fetchText, fetchPostText, xhrText, beaconAccepted,
            requestText,
            requestEvidence: {
              url: overriddenRequest.url, method: overriddenRequest.method,
              header: overriddenRequest.headers.get('x-archive-test'),
              contentType: overriddenRequest.headers.get('content-type'),
              originalBody: relativeRequestBody, overriddenBody: overriddenRequestBody,
              isRequest: overriddenRequest instanceof Request
            },
            workerStarted, sharedWorkerStarted, unsupported,
            popupBlocked: popup === null, locationError
          };
        }""",
        live_origin,
    )


def _assert_runtime_srcset_matches_python(frame, scenario: _Scenario) -> None:  # type: ignore[no-untyped-def]
    values = [
        "/crop,small.png 1x, /crop,large.png 2x",
        "/c_scale,w_400/sample.jpg 400w, /large.png 800w",
        "/photo.png?auto=format,compress&w=400 400w, /large.png 800w",
        "/one.png,/two.png",
        ",, \t/small.png\t1x,\n/large.png\r\n2x,\f/wide.png 640w  ",
        "/non breaking.png 1x, /large.png 2x",
        "/it's.png 1x, /large.png 2x",
        "/image.png future(a,b), /large.png 2x",
        "/small.png,, \t/large.png,,",
        "/a.png 1x, /a.png future(a,b), /b.png 640w",
        "data:image/png;base64,abc",
        "data:image/png;base64,abc 1x, /large.png 2x",
        "data:image/svg+xml,%3Csvg%3E,a,b%3C/svg%3E, /large.png",
        f"{scenario.replay_origin}/render/3/{scenario.live_origin}/crop,small.png 1x",
        " ,\t,\n ",
        "",
    ]
    observed = frame.evaluate(
        """values => values.map((value) => {
          const source = document.createElement('source');
          source.srcset = value;
          const property = source.getAttribute('srcset');
          source.setAttribute('srcset', value);
          const attribute = source.getAttribute('srcset');
          source.srcset = property;
          return {property, attribute, repeated: source.getAttribute('srcset')};
        })""",
        values,
    )
    for value, result in zip(values, observed, strict=True):
        expected = rewrite_srcset(
            value,
            base_url=f"{scenario.live_origin}/page.html",
            parent_timestamp=_TIMESTAMP,
            replay_origin=scenario.replay_origin,
        )
        assert result == {"property": expected, "attribute": expected, "repeated": expected}


def _wait_for_archive_paths(scenario: _Scenario, expected: set[str], timeout: float = 10) -> list[_RequestRecord]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        records = scenario.archive_snapshot()
        observed = {urlsplit(record.target).path for record in records}
        if expected <= observed:
            return records
        time.sleep(0.02)
    missing = expected - {urlsplit(record.target).path for record in scenario.archive_snapshot()}
    pytest.fail(f"archive origin did not receive mapped paths: {sorted(missing)}")


@pytest.mark.parametrize("browser_name", ["chromium", "firefox"])
def test_remote_browser_replay_never_connects_to_the_live_origin(browser_name: str) -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    scenario = _Scenario()
    with (
        _serve(_live_responder(scenario)) as live_server,
        _serve(_archive_responder(scenario)) as app_server,
    ):
        scenario.live_origin = live_server.origin
        scenario.app_origin = app_server.origin
        scenario.replay_origin = app_server.origin + "/replay"

        manager = playwright.sync_playwright().start()
        try:
            try:
                # These origins are local fixtures. An inherited proxy can
                # intercept loopback requests before either recorder sees them.
                browser = getattr(manager, browser_name).launch(
                    headless=True,
                    env={key: value for key, value in os.environ.items()
                         if key.lower() not in {"http_proxy", "https_proxy", "all_proxy"}},
                )
            except playwright.Error as exc:
                pytest.skip(f"Playwright {browser_name} is unavailable: {exc}")
            try:
                page = browser.new_page()
                page.goto(f"{scenario.app_origin}/open", wait_until="load")
                payload_frame = next(
                    frame for frame in page.frames if frame.url.startswith(f"{scenario.replay_origin}/render/{_TIMESTAMP}/")
                )
                payload_frame.wait_for_function("window.__earlyArchiveScriptRan === true")
                _assert_runtime_srcset_matches_python(payload_frame, scenario)
                results = _exercise_dynamic_surfaces(payload_frame, scenario.live_origin)

                expected_paths = {
                    "/page.html",
                    "/early.css",
                    "/early.js",
                    "/module.js",
                    "/module-dependency.js",
                    "/inline-module-dependency.js",
                    "/static.png",
                    "/static-srcset,crop.png",
                    "/static-css.png",
                    "/dynamic-src.png",
                    "/dynamic-srcset,crop.png",
                    "/dynamic-attribute.png",
                    "/dynamic-style-property.png",
                    "/dynamic-style-attribute.png",
                    "/dynamic-style-rule.png",
                    "/fetch-get",
                    "/fetch-post",
                    "/request-relative",
                    "/xhr-post",
                    "/beacon",
                    "/form-get",
                    "/form-post",
                    "/navigation",
                    "/static-frame.html",
                }
                records = _wait_for_archive_paths(scenario, expected_paths)
                page.wait_for_timeout(250)

                assert results["earlyScript"] is True
                assert results["moduleScript"] is True
                assert results["inlineModuleScript"] is True
                assert results["imageResults"] == [True, True, True]
                assert payload_frame.locator("#static-srcset").get_attribute("srcset") == (
                    f"{scenario.replay_origin}/render/{_TIMESTAMP}/"
                    f"{scenario.live_origin}/static-srcset,crop.png 1x"
                )
                assert results["fetchText"] == "archived"
                assert results["fetchPostText"] == "archived"
                assert results["requestText"] == "archived"
                assert results["requestEvidence"] == {
                    "url": (
                        f"{scenario.replay_origin}/render/{_TIMESTAMP}/"
                        f"{scenario.live_origin}/request-relative"
                    ),
                    "method": "POST",
                    "header": "overridden",
                    "contentType": "text/plain",
                    "originalBody": "request-body",
                    "overriddenBody": "request-body",
                    "isRequest": True,
                }
                assert results["xhrText"] == "archived"
                assert results["beaconAccepted"] is True
                assert (results["workerStarted"], results["sharedWorkerStarted"]) == (False, False)
                assert next(
                    frame for frame in page.frames if frame.url.endswith("/static-frame.html")
                ).title() == "Archived navigation"
                assert results["unsupported"].pop("ServiceWorker", "NotSupportedError") == "NotSupportedError"
                assert results["unsupported"] == {
                    "WebSocket": "NotSupportedError",
                    "EventSource": "NotSupportedError",
                    "RTCPeerConnection": "NotSupportedError",
                    "DELETE": "NotSupportedError",
                }
                assert results["popupBlocked"] is True

                by_path = {urlsplit(record.target).path: record for record in records}
                assert all(record.target.startswith(scenario.live_origin) for record in records)
                assert by_path["/fetch-post"].method == "POST"
                assert by_path["/fetch-post"].body == b"fetch-post-body"
                assert by_path["/request-relative"].method == "POST"
                assert by_path["/request-relative"].body == b"request-body"
                assert by_path["/xhr-post"].method == "POST"
                assert by_path["/xhr-post"].body == b"xhr-post-body"
                assert by_path["/form-get"].method == "GET"
                assert urlsplit(by_path["/form-get"].target).query == "value=get+value"
                assert by_path["/form-post"].method == "POST"
                assert by_path["/form-post"].body == b"value=post+value"
                assert by_path["/beacon"].method == "POST"
                assert by_path.keys().isdisjoint({"/worker.js", "/shared-worker.js"})

            finally:
                browser.close()
        finally:
            manager.stop()
        assert scenario.live_snapshot() == []
        assert live_server.connection_count == 0
