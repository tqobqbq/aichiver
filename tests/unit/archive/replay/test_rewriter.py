from aichiver.archive.replay.rewriter import (
    rewrite_replay_css,
    rewrite_replay_html,
    rewrite_replay_javascript,
)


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


def test_runtime_intercepts_dynamic_requests_and_blocks_unsupported_network_apis() -> None:
    rewritten = rewrite_replay_html(
        "<html><head></head><body></body></html>",
        base_url="https://example.com/",
        parent_timestamp=9,
        replay_origin=REPLAY_ORIGIN,
    )

    for evidence in (
        "window.fetch",
        "window.Request",
        "XMLHttpRequest.prototype.open",
        "navigator.sendBeacon",
        "Element.prototype.setAttribute",
        "MutationObserver",
        "window.Worker",
        "window.SharedWorker",
        "navigator.serviceWorker.register",
        "window.WebSocket",
        "window.EventSource",
        "RTCPeerConnection",
        "CSSStyleDeclaration.prototype.setProperty",
        "Element.prototype.setAttributeNS",
        "window.open",
    ):
        assert evidence in rewritten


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
