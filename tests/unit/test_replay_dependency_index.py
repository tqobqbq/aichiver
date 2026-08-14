import pytest

from webarchiver.replay.dependency_index import build_dependency_index, decide_replay_rewrite


def test_decide_replay_rewrite_is_content_type_aware() -> None:
    assert decide_replay_rewrite("text/html; charset=utf-8").mode == "html"
    assert decide_replay_rewrite("text/css").mode == "css"
    assert decide_replay_rewrite("image/png").mode == "pass_through"


@pytest.mark.parametrize(
    "content_type",
    [
        "multipart/x-html-stream",
        'multipart/css; profile="stream"',
    ],
)
def test_decide_replay_rewrite_never_rewrites_multipart(
    content_type: str,
) -> None:
    decision = decide_replay_rewrite(
        content_type,
        decoded_text='<html><img src="/must-remain-byte-exact"></html>',
    )

    assert decision.mode == "pass_through"
    assert decision.should_rewrite is False
    assert decision.reason == "multipart_content_type"


@pytest.mark.parametrize(
    "content_type",
    [
        "text/html; charset=utf-8; boundary",
        "text/css; boundary",
        "application/javascript; boundary",
        "multipart/mixed; boundary",
    ],
)
def test_persisted_boundary_marker_forces_byte_exact_pass_through(
    content_type: str,
) -> None:
    decision = decide_replay_rewrite(
        content_type,
        decoded_text='<html><img src="/must-remain-byte-exact"></html>',
    )

    assert decision.mode == "pass_through"
    assert decision.should_rewrite is False
    assert decision.reason == "boundary_framed_content_type"
    assert decision.boundary_framed is True


def test_dependency_index_preserves_marker_and_does_not_parse_framed_html() -> None:
    index = build_dependency_index(
        '<html><img src="/must-not-be-indexed"></html>',
        content_type="text/html; charset=utf-8; boundary",
        base_url="https://example.com/page",
    )

    assert index["content_type"] == "text/html; boundary"
    assert index["rewrite_decision"] == {
        "mode": "pass_through",
        "should_rewrite": False,
        "reason": "boundary_framed_content_type",
    }
    assert index["dependencies"] == []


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
