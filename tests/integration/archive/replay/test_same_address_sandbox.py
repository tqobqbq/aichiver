from urllib.parse import urlencode

from playwright.sync_api import sync_playwright

from aichiver.api.package_render import _wrapper
from aichiver.api.render_sandbox import sandbox_headers
from site_package_sdk import CaptureRef
from tests.integration.archive.replay.test_browser_network_isolation import _serve


def test_single_address_render_is_opaque_and_only_reads_archive_resources():
    requests = []
    def respond(request):
        requests.append((request.command, request.path))
        origin = request.server.origin
        if request.path == '/open':
            response = _wrapper('https://example.com/page', CaptureRef('get', 7), origin)
            headers, body = dict(response.headers), response.body
        elif request.path.startswith('/package-render/'):
            headers = {**sandbox_headers(origin), 'Content-Type': 'text/html; charset=utf-8'}
            body = b'<h1>Saved capture</h1><script>window.ran = true</script>'
        elif request.path == '/replay/render/100/https://example.com/data':
            headers = {**sandbox_headers(origin), 'Content-Type': 'text/plain'}
            body = b'archived resource'
        else:
            request.send_response(404)
            request.end_headers()
            return
        request.send_response(200)
        for key, value in headers.items():
            request.send_header(key, value)
        request.end_headers()
        request.wfile.write(body)
    with _serve(respond) as server, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=['--no-sandbox'])
        try:
            page = browser.new_page()
            page.goto(server.origin + '/open')
            frame = page.frames[1]
            assert frame.locator('h1').inner_text() == 'Saved capture'
            assert frame.evaluate('window.ran') is True
            result = frame.evaluate("async (origin) => {\n              const blocked = (run) => { try { run(); return false } catch (_) { return true } };\n              const parent = blocked(() => window.parent.document.body);\n              const storage = blocked(() => localStorage.getItem('console'));\n              const denied = await fetch(origin + '/api/site-ai/llm-config', {method:'PUT', body:'{}'}).then(() => false, () => true);\n              const remote = await fetch('http://127.0.0.1:9/unwanted').then(() => false, () => true);\n              const archive = await fetch(origin + '/replay/render/100/https://example.com/data').then(r => r.text());\n              return {parent, storage, denied, remote, archive};\n            }", server.origin)
            assert result == {'parent': True, 'storage': True, 'denied': True, 'remote': True, 'archive': 'archived resource'}
            assert not any(path.startswith('/api/') for _, path in requests)
            # Directly opening the payload keeps the response's CSP sandbox.
            page.goto(server.origin + '/package-render/get/7/document?' + urlencode({'url': 'https://example.com/page'}))
            assert page.evaluate("() => {try {localStorage.getItem('console'); return false} catch (_) {return true}}")
        finally:
            browser.close()
