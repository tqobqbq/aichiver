from webarchiver.replay.dependency_index import build_dependency_index, decide_replay_rewrite


def test_decide_replay_rewrite_is_content_type_aware() -> None:
    assert decide_replay_rewrite("text/html; charset=utf-8").mode == "html"
    assert decide_replay_rewrite("text/css").mode == "css"
    assert decide_replay_rewrite("image/png").mode == "pass_through"


def test_build_dependency_index_extracts_html_and_inline_css_dependencies() -> None:
    html = """
    <html><head><link rel="stylesheet" href="/app.css"></head>
    <body>
      <img src="images/logo.png" srcset="small.png 1x, /large.png 2x">
      <form action="/submit"></form>
      <div style="background:url('../hero.jpg')"></div>
      <a href="mailto:test@example.com">mail</a>
    </body></html>
    """

    index = build_dependency_index(
        html,
        content_type="text/html",
        base_url="https://example.com/path/page.html",
    )

    assert index["dependency_index_version"] == "2026-05-16.1"
    assert index["base_url"] == "https://example.com/path/page.html"
    assert [item["resolved_url"] for item in index["dependencies"]] == [
        "https://example.com/app.css",
        "https://example.com/path/images/logo.png",
        "https://example.com/path/small.png",
        "https://example.com/large.png",
        "https://example.com/submit",
        "https://example.com/hero.jpg",
    ]
    assert "mailto:test@example.com" not in {item["original"] for item in index["dependencies"]}


def test_build_dependency_index_extracts_css_url_dependencies() -> None:
    index = build_dependency_index(
        "body{background:url('../img/bg.png')} @font-face{src:url(/font.woff2)}",
        content_type="text/css",
        base_url="https://example.com/assets/site.css",
    )

    assert [item["resolved_url"] for item in index["dependencies"]] == [
        "https://example.com/img/bg.png",
        "https://example.com/font.woff2",
    ]
