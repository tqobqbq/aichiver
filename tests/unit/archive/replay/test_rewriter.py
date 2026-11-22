import json

import pytest

from aichiver.archive.replay.rewriter import (
    archived_url,
    replay_runtime_script,
    replay_worker_runtime_script,
    rewrite_replay_css,
    rewrite_replay_html,
    rewrite_replay_javascript,
    rewrite_srcset,
)
from aichiver.parsing.links import srcset_url_spans


REPLAY_ORIGIN = "https://replay.archive.test"


def test_html_rewriter_covers_static_urls_before_archived_scripts() -> None:
    source = """<!doctype html><html><head>
    <meta http-equiv="Content-Security-Policy" content="default-src https:">
    <script src="/early.js" integrity="sha256-old"></script>
    <script type="module">import '/inline-module.js'; import('./dynamic-module.js');</script>
    <link rel="preconnect" href="https://live.example">
    <style>.hero { background: url('../hero.png') }</style>
    </head><body>
    <a href="/about" ping="https://tracker.test/p">About</a>
    <img src="images/logo.png" srcset="small.png 1x, /large.png 2x">
    <form action="/submit"><button formaction="/alternate">Send</button></form>
    <object data="/document.pdf"></object>
    <div style="background:url('/inline.png')"></div>
    <iframe srcdoc="&lt;img src='frame.png'&gt;"></iframe>
    </body></html>"""

    rewritten = rewrite_replay_html(
        source,
        base_url="https://example.com/path/page.html",
        parent_timestamp=1_700_000_000,
        replay_origin=REPLAY_ORIGIN,
    )

    prefix = f"{REPLAY_ORIGIN}/render/1700000000/"
    assert rewritten.index("data-aichiver-replay-runtime") < rewritten.index("early.js")
    assert f'{prefix}https://example.com/early.js' in rewritten
    assert f"import '{prefix}https://example.com/inline-module.js'" in rewritten
    assert f"import('{prefix}https://example.com/path/dynamic-module.js')" in rewritten
    assert f'{prefix}https://example.com/about' in rewritten
    assert f'{prefix}https://example.com/path/images/logo.png' in rewritten
    assert f'{prefix}https://example.com/large.png' in rewritten
    assert f'{prefix}https://example.com/submit' in rewritten
    assert f'{prefix}https://example.com/alternate' in rewritten
    assert f'{prefix}https://example.com/document.pdf' in rewritten
    assert f'{prefix}https://example.com/inline.png' in rewritten
    assert f'{prefix}https://example.com/path/frame.png' in rewritten
    assert f'{prefix}https://example.com/hero.png' in rewritten
    assert "Content-Security-Policy" not in rewritten
    assert "preconnect" not in rewritten
    assert "integrity=" not in rewritten
    assert " ping=" not in rewritten


def test_html_rewriter_preserves_local_schemes_and_rewrites_meta_refresh_and_base() -> None:
    source = """<html><head><base href="/assets/"><meta http-equiv="refresh" content="0; URL=next.html"></head>
    <body><a href="#part">Part</a><a href="mailto:test@example.com">Mail</a>
    <img src="data:image/png;base64,abc"></body></html>"""

    rewritten = rewrite_replay_html(
        source,
        base_url="https://example.com/root/page",
        parent_timestamp=25,
        replay_origin=REPLAY_ORIGIN,
    )

    assert f"{REPLAY_ORIGIN}/render/25/https://example.com/assets/" in rewritten
    assert f"{REPLAY_ORIGIN}/render/25/https://example.com/assets/next.html" in rewritten
    assert 'href="#part"' in rewritten
    assert 'href="mailto:test@example.com"' in rewritten
    assert 'src="data:image/png;base64,abc"' in rewritten


@pytest.mark.parametrize("value, urls", [
    ("/crop,small.png 1x, /crop,large.png 2x", ["/crop,small.png", "/crop,large.png"]),
    (
        "https://res.cloudinary.com/demo/image/upload/c_scale,w_400/sample.jpg 400w, /large.png 800w",
        ["https://res.cloudinary.com/demo/image/upload/c_scale,w_400/sample.jpg", "/large.png"],
    ),
    (
        "https://images.example.test/photo.png?auto=format,compress&w=400 400w, /large.png 800w",
        ["https://images.example.test/photo.png?auto=format,compress&w=400", "/large.png"],
    ),
    ("/one.png,/two.png", ["/one.png,/two.png"]),
    (",, \t/small.png\t1x,\n/large.png\r\n2x,\f/wide.png 640w  ", ["/small.png", "/large.png", "/wide.png"]),
    ("/image.png future(a,b), /large.png 2x", ["/image.png", "/large.png"]),
    ("/non breaking.png 1x, /large.png 2x", ["/non breaking.png", "/large.png"]),
    ("/it's.png 1x, /large.png 2x", ["/it's.png", "/large.png"]),
    ("/small.png,, \t/large.png,,", ["/small.png", "/large.png"]),
    ("/a.png 1x, /a.png future(a,b), /b.png 640w", ["/a.png", "/a.png", "/b.png"]),
    ("data:image/png;base64,abc", ["data:image/png;base64,abc"]),
    ("data:image/png;base64,abc 1x, /large.png 2x", ["data:image/png;base64,abc", "/large.png"]),
    (
        "data:image/svg+xml,%3Csvg%3E,a,b%3C/svg%3E, /large.png",
        ["data:image/svg+xml,%3Csvg%3E,a,b%3C/svg%3E", "/large.png"],
    ),
    (f"{REPLAY_ORIGIN}/render/3/https://example.com/crop,small.png 1x", [
        f"{REPLAY_ORIGIN}/render/3/https://example.com/crop,small.png",
    ]),
    (" ,\t,\n ", []),
])
def test_srcset_rewriter_changes_only_shared_url_ranges_and_is_idempotent(value, urls) -> None:
    options = {
        "base_url": "https://example.com/path/page.html",
        "parent_timestamp": 9,
        "replay_origin": REPLAY_ORIGIN,
    }
    ranges = list(srcset_url_spans(value))
    assert [value[start:end] for start, end in ranges] == urls
    expected = value
    for start, end in reversed(ranges):
        expected = expected[:start] + archived_url(value[start:end], **options) + expected[end:]

    rewritten = rewrite_srcset(value, **options)

    assert rewritten == expected
    assert rewrite_srcset(rewritten, **options) == rewritten


@pytest.mark.parametrize("value", [None, ""])
def test_srcset_rewriter_preserves_missing_and_empty_values(value) -> None:
    assert rewrite_srcset(
        value,
        base_url="https://example.com/",
        parent_timestamp=9,
        replay_origin=REPLAY_ORIGIN,
    ) == value


def test_css_tokenizer_rewrites_url_and_import_without_touching_strings_or_comments() -> None:
    rewritten = rewrite_replay_css(
        "/* url(/ignored) */ .x{content:'url(/also-ignored)';background:url(../img/bg.png)} "
        "@import \"/theme.css\" screen; @font-face{src:url('/font.woff2')}",
        base_url="https://example.com/assets/site.css",
        parent_timestamp=4,
        replay_origin=REPLAY_ORIGIN,
    )

    prefix = f"{REPLAY_ORIGIN}/render/4/"
    assert "/* url(/ignored) */" in rewritten
    assert "content:'url(/also-ignored)'" in rewritten
    assert f"{prefix}https://example.com/img/bg.png" in rewritten
    assert f"{prefix}https://example.com/theme.css" in rewritten
    assert f"{prefix}https://example.com/font.woff2" in rewritten


@pytest.mark.parametrize("quote", ["'", '"', ""])
def test_css_url_keeps_paired_quotes_and_quotes_unquoted_values(quote) -> None:
    rewritten = rewrite_replay_css(
        f".x{{background:url({quote}/image.png{quote})}}",
        base_url="https://example.com/style.css",
        parent_timestamp=4,
        replay_origin=REPLAY_ORIGIN,
    )

    output_quote = quote or "'"
    mapped = f"{REPLAY_ORIGIN}/render/4/https://example.com/image.png"
    assert rewritten == f".x{{background:url({output_quote}{mapped}{output_quote})}}"


def test_runtime_intercepts_dynamic_requests_and_blocks_unsupported_network_apis() -> None:
    rewritten = rewrite_replay_html(
        "<html><head></head><body></body></html>",
        base_url="https://example.com/",
        parent_timestamp=9,
        replay_origin=REPLAY_ORIGIN,
    )

    for evidence in (
        "self.fetch",
        "self.Request",
        "self.XMLHttpRequest.prototype.open",
        "navigator.sendBeacon",
        "Element.prototype.setAttribute",
        "MutationObserver",
        "self.Worker",
        "self.SharedWorker",
        "navigator.serviceWorker.register",
        "'WebSocket'",
        "'EventSource'",
        "'WebTransport'",
        "'RTCPeerConnection'",
        "'webkitRTCPeerConnection'",
        "if (self[name]) self[name] = blocked(name)",
        "CSSStyleDeclaration.prototype.setProperty",
        "Element.prototype.setAttributeNS",
        "window.open",
    ):
        assert evidence in rewritten


@pytest.mark.parametrize("runtime", [replay_runtime_script, replay_worker_runtime_script])
def test_runtime_core_escapes_config_and_keeps_network_policy(runtime) -> None:
    base_url = "https://example.com/</script><script>"
    rewritten = runtime(
        base_url=base_url,
        parent_timestamp=9,
        replay_origin=REPLAY_ORIGIN + "/",
    )
    config = rewritten.split("const config = ", 1)[1].split(";\n", 1)[0]

    assert "<" not in config
    assert "\\u003c/script>" in config
    assert json.loads(config) == {
        "originalBase": base_url,
        "parentTimestamp": 9,
        "replayOrigin": REPLAY_ORIGIN,
    }
    for evidence in (
        "const toReplayUrl =",
        "value.startsWith(replayRoutePrefix)",
        "throw new TypeError('Archived URL is invalid')",
        "normalized !== 'GET' && normalized !== 'POST'",
        "self.Request.prototype = NativeRequest.prototype",
        "nativeFetch.call(this, mappedRequest(input, init))",
        "if (self.XMLHttpRequest)",
        "if (self.Worker)",
        "if (self.SharedWorker)",
        "if (self[name]) self[name] = blocked(name)",
    ):
        assert evidence in rewritten
    assert rewritten.count("const skip =") == 1
    assert rewritten.count("const mappedRequest =") == 1
    assert "__AICHIVER_CONFIG__" not in rewritten


def test_worker_runtime_has_import_scripts_but_no_window_or_dom_hooks() -> None:
    rewritten = replay_worker_runtime_script(
        base_url="https://example.com/worker.js",
        parent_timestamp=9,
        replay_origin=REPLAY_ORIGIN,
    )

    assert "self.importScripts =" in rewritten
    assert "urls.map(toReplayUrl)" in rewritten
    for page_hook in (
        "<script", "window.", "document.", "Element.prototype", "MutationObserver",
        "CSSStyle", "navigator.sendBeacon", "navigator.serviceWorker", "mapSrcset", "mapCss",
    ):
        assert page_hook not in rewritten


def test_javascript_rewriter_maps_only_proven_module_url_specifiers() -> None:
    source = """
    import "/root.js";
    export { value } from '../dep.js';
    const lazy = import("https://cdn.example/lazy.js");
    import "bare-package";
    const text = 'import "/inside-string.js"';
    const pattern = /import "\\/inside-regex.js"/;
    // import "/inside-comment.js";
    """

    rewritten = rewrite_replay_javascript(
        source,
        base_url="https://example.com/assets/app.js",
        parent_timestamp=12,
        replay_origin=REPLAY_ORIGIN,
    )

    prefix = f"{REPLAY_ORIGIN}/render/12/"
    assert f'import "{prefix}https://example.com/root.js"' in rewritten
    assert f"from '{prefix}https://example.com/dep.js'" in rewritten
    assert f'import("{prefix}https://cdn.example/lazy.js")' in rewritten
    assert 'import "bare-package"' in rewritten
    assert 'import "/inside-string.js"' in rewritten
    assert '/import "\\/inside-regex.js"/' in rewritten
    assert '// import "/inside-comment.js"' in rewritten


def test_rewriter_reuses_configured_origin_for_every_link(monkeypatch) -> None:
    from aichiver.config import Settings
    from aichiver import url_identity

    origin = Settings(replay_origin="https://BÜCHER.example:443/").replay_origin
    observed = []
    validate = url_identity._validated_url

    def record(value):
        observed.append(value)
        return validate(value)

    monkeypatch.setattr(url_identity, "_validated_url", record)
    result = rewrite_replay_html(
        '<html><a href="/a">a</a><img src="/b"><link rel="stylesheet" href="/c"></html>',
        base_url="https://example.com/", parent_timestamp=123, replay_origin=origin,
    )
    assert origin == "https://xn--bcher-kva.example"
    assert all(f"{origin}/render/123/https://example.com/{path}" in result for path in "abc")
    assert origin not in observed
