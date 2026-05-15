from webarchiver.replay.rewriter import rewrite_replay_css, rewrite_replay_html


def test_rewrite_replay_html_rewrites_static_urls_and_injects_runtime() -> None:
    html = """
    <!doctype html><html><head><link rel="stylesheet" href="/app.css"></head>
    <body>
      <a href="/about">About</a>
      <img src="images/logo.png" srcset="small.png 1x, /large.png 2x">
      <form action="/submit"></form>
      <div style="background:url('/hero.jpg')"></div>
    </body></html>
    """

    rewritten = rewrite_replay_html(
        html,
        base_url="https://example.com/path/page.html",
        capture_kind="get",
        capture_id=4,
    )

    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fapp.css" in rewritten
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fabout" in rewritten
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fpath%2Fimages%2Flogo.png" in rewritten
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Flarge.png" in rewritten
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fsubmit" in rewritten
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fhero.jpg" in rewritten
    assert "data-webarchiver-replay-runtime" in rewritten
    assert "window.fetch" in rewritten
    assert "XMLHttpRequest.prototype.open" in rewritten


def test_rewrite_replay_html_leaves_non_fetchable_urls_alone() -> None:
    html = '<html><body><a href="mailto:test@example.com">mail</a><img src="data:image/png;base64,abc"></body></html>'

    rewritten = rewrite_replay_html(
        html,
        base_url="https://example.com/",
        capture_kind="get",
        capture_id=4,
    )

    assert 'href="mailto:test@example.com"' in rewritten
    assert 'src="data:image/png;base64,abc"' in rewritten


def test_rewrite_replay_css_rewrites_url_tokens() -> None:
    rewritten = rewrite_replay_css(
        "body{background:url('../img/bg.png')} @font-face{src:url(/font.woff2)}",
        base_url="https://example.com/assets/site.css",
        capture_kind="get",
        capture_id=4,
    )

    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fimg%2Fbg.png" in rewritten
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Ffont.woff2" in rewritten
