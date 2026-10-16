from __future__ import annotations

import codecs

import pytest

from aichiver.extract.document_text import (
    decode_artifact_document,
    mining_readable_text,
)


def test_html_preserves_complete_inline_names_and_paragraph_boundaries() -> None:
    document = (
        "<article><header><h1>マリア<span>様がみてる</span></h1></header>"
        "<p>福沢<b>祐巳</b>と小笠原祥子。</p>"
        "<p>Maria-<em>sama</em> ga Miteru &amp; Yumi</p></article>"
    )
    assert mining_readable_text(document.encode(), "text/html", 200) == (
        "マリア様がみてる\n福沢祐巳と小笠原祥子。\nMaria-sama ga Miteru & Yumi"
    )


def test_html_source_whitespace_is_soft_but_br_and_pre_are_hard() -> None:
    document = (
        "<p>New<span> </span>York<!-- comment --> City\n with <b>friends</b>.</p>"
        "<div>first<br/>second</div><pre>third\r\nfourth</pre>"
    )
    assert mining_readable_text(document.encode(), "text/html", 200) == (
        "New York City with friends.\nfirst\nsecond\nthird\nfourth"
    )


def test_html_removes_scripts_navigation_and_template_content() -> None:
    document = (
        "<html><head><title>Site title</title><meta charset='utf-8'></head>"
        "<body><header>Site header</header><nav><img/><a>Navigation</a></nav>"
        "<main><p>山<span>百合</span>会<script>track()</script>。</p>"
        "<aside>Sidebar</aside><template><p>Hidden copy</p></template>"
        "<form><input value='noise'>Search controls</form>"
        "<style>.hidden { content: 'noise' }</style><noscript>Fallback</noscript>"
        "<iframe>Frame</iframe><svg><text>Icon</text></svg><canvas>Canvas</canvas>"
        "<p>正文</p></main><footer>Global footer</footer></body></html>"
    )
    assert mining_readable_text(document.encode(), "text/html", 200) == "山百合会。\n正文"


def test_malformed_skipped_region_does_not_swallow_later_content() -> None:
    document = "<nav><div><a>Navigation</nav><p>Useful body</p>"
    assert mining_readable_text(document.encode(), "text/html", 200) == "Useful body"


@pytest.mark.parametrize("content_type", ["text/html", "application/xhtml+xml"])
def test_empty_extraction_is_not_background_text(content_type: str) -> None:
    assert mining_readable_text(b"<head>hidden</head><nav>links</nav>", content_type, 200) is None


def test_plain_text_keeps_line_boundaries_and_literal_angle_brackets() -> None:
    assert mining_readable_text(
        "  First <name>\r\n\r\nSecond\u2028第三行\ttext  ".encode(), "text/plain", 206
    ) == "First <name>\nSecond\n第三行 text"


@pytest.mark.parametrize("status", [199, 204, 205, 301, 404, 500])
def test_only_successful_nonempty_responses_supply_text(status: int) -> None:
    assert mining_readable_text(b"plain content", "text/plain", status) is None


@pytest.mark.parametrize("body, content_type", [
    (b"", "text/plain"),
    (b"  \r\n", "text/plain"),
    (b"readable ASCII", "application/octet-stream"),
    (b"readable ASCII", "image/png"),
    (b"%PDF-1.7 text", "application/pdf"),
    (b'{"profile":"aichiver.site-ai-useful-artifact-v1","useful_text":"legacy"}', "application/json"),
    (b"\x89PNG\x00binary", "text/plain"),
    (b"\x01binary\x02", "text/plain"),
    (b"binary\x00body", "text/plain; charset=utf-8"),
])
def test_empty_unsupported_and_binary_inputs_are_ignored(body: bytes, content_type: str) -> None:
    assert mining_readable_text(body, content_type, 200) is None


@pytest.mark.parametrize("encoding", ["utf-8", "shift_jis", "euc_jp"])
def test_declared_charset_decodes_japanese_names(encoding: str) -> None:
    text = "マリア様がみてる 福沢祐巳"
    assert mining_readable_text(
        text.encode(encoding), f'text/plain; charset="{encoding}"', 200
    ) == text


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-32"])
def test_bom_precedes_a_misleading_charset(encoding: str) -> None:
    text = "玛莉亚的凝望\nマリみて"
    assert mining_readable_text(
        text.encode(encoding), "text/plain; charset=iso-8859-1", 200
    ) == text


def test_unknown_charset_falls_back_to_utf8() -> None:
    text = "圣母在上"
    assert mining_readable_text(text.encode(), "text/plain; charset=unknown-codec", 200) == text


def test_existing_artifact_decoder_retains_utf8_bom_behavior() -> None:
    assert decode_artifact_document(codecs.BOM_UTF8 + "福沢祐巳".encode()) == "福沢祐巳"


@pytest.mark.parametrize("document", [
    "<body>Checking your browser before accessing</body>",
    "<script src='/cdn-cgi/challenge-platform/challenge.js'></script><p>Waiting</p>",
])
def test_shared_challenge_filter_skips_successful_challenge_pages(document: str) -> None:
    assert mining_readable_text(document.encode(), "text/html", 200) is None


def test_malformed_markup_declaration_keeps_remaining_readable_text() -> None:
    assert mining_readable_text(b"<![invalid[ text ]><p>body</p>", "text/html", 200) == "body"
