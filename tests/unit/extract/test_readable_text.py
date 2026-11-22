import pytest

from aichiver.extract import readable_text
from aichiver.extract.readable_text import (
    page_text_views,
    readable_text_preview,
    readability_signal,
)


def test_label_text_preserves_title_blocks_and_link_text_without_targets() -> None:
    document = (
        '<html><head><title>Topic directory</title><style>private css</style></head><body>'
        '<main><h1>Topic</h1><p>Introductory text.</p><ul><li>'
        '<a href="https://example.com/private" title="attribute secret">Related <b>article</b></a>'
        '</li></ul></main><script>tracking secret</script></body></html>'
    )
    plain, label, signal = page_text_views(document)
    assert plain == readable_text_preview(document)
    assert signal == readability_signal(document)
    assert label == 'Title: Topic directory\nTopic\nIntroductory text.\n<a> Related article </a>'
    assert not any(value in label for value in ('private', 'secret', 'https://'))


def test_label_text_does_not_present_named_or_script_anchors_as_discovery_links() -> None:
    _, label, _ = page_text_views(
        '<p><a name="section">Section heading</a></p><a href="#section">Jump</a>'
        '<a href="javascript:run()">Action</a><a href="/article">Article</a>'
    )
    assert label.count('<a>') == 1
    assert '<a> Article </a>' in label
    assert 'Section heading' in label


def test_readable_text_preview_returns_plain_text_unchanged() -> None:
    assert readable_text_preview("plain body text") == "plain body text"


def test_readable_text_preview_keeps_ordinary_dom_text_and_skips_only_non_text_tags() -> None:
    html = (
        "<html><head><title>Template title</title><script>track()</script></head>"
        "<body><header>Site navigation</header><main><h1>Article</h1><p>Useful body.</p></main>"
        "<footer>Footer links</footer></body></html>"
    )

    assert readable_text_preview(html) == "Site navigation Article Useful body. Footer links"


def test_readable_text_preview_fails_closed_for_html_without_readable_nodes() -> None:
    html = "<html><head><script>topic poisoning</script></head><body><nav>Links</nav></body></html>"

    assert readable_text_preview(html) == "Links"


def test_readable_text_preview_preserves_content_under_root_layout_classes() -> None:
    html = (
        "<html><body class='page-sidebar'><main><article>"
        "<h1>Useful title</h1><p>Useful article body.</p>"
        "</article></main></body></html>"
    )

    assert readable_text_preview(html) == "Useful title Useful article body."


def test_readable_text_preview_does_not_use_layout_attributes_to_suppress_text() -> None:
    html = (
        "<html><body>"
        "<aside class='related-links'>Related story that should not rank</aside>"
        "<div id='share-tools'>Share this article</div>"
        "<section role='complementary'>Sidebar newsletter signup</section>"
        "<main><article><h1>Useful title</h1><p>Useful article body.</p></article></main>"
        "<div class='comments'>Reader comments template</div>"
        "</body></html>"
    )

    assert readable_text_preview(html) == (
        "Related story that should not rank Share this article Sidebar newsletter signup "
        "Useful title Useful article body. Reader comments template"
    )


def test_readable_text_preview_uses_only_static_structural_exclusions() -> None:
    html = (
        "<html><head><title>head title</title></head><body>"
        "<a hidden>hidden attribute text</a>"
        "<span aria-hidden='true'>ARIA text</span>"
        "<div style='display:none'>CSS-hidden text</div>"
        "<title>body title text</title>"
        "<script>script text</script><style>style text</style>"
        "<noscript>noscript text</noscript><template>template text</template>"
        "</body></html>"
    )

    assert readable_text_preview(html) == (
        "hidden attribute text ARIA text CSS-hidden text body title text"
    )


def test_combined_analysis_preserves_preview_and_signal_semantics() -> None:
    html = (
        "<html lang='en'><head><title>Example</title></head><body>"
        "<nav>Navigation</nav><main><h1>Heading</h1>"
        "<p>Useful article text with enough detail for readability.</p></main>"
        "<footer>Footer</footer></body></html>"
    )

    preview, _label, signal = page_text_views(html)

    assert preview == readable_text_preview(html)
    assert signal == readability_signal(html)


def test_readability_signal_marks_article_like_html_as_probably_readable() -> None:
    html = (
        "<html><body><main><article>"
        "<h1>Useful title</h1>"
        "<p>This article body has enough focused prose to look useful for search, "
        "AI trial review, and a future derived WET text layer.</p>"
        "<p>It keeps a second paragraph with more natural language so the signal can "
        "separate article content from short template labels.</p>"
        "</article></main></body></html>"
    )

    assert callable(getattr(readable_text, "readability_signal", None))

    signal = readable_text.readability_signal(html)

    assert signal["version"] == "2026-11-03.1"
    assert signal["is_probably_readable"] is True
    assert signal["text_length"] >= 180
    assert signal["paragraph_count"] == 2
    assert signal["content_block_count"] >= 2
    assert signal["score"] >= 100
    assert signal["template_noise_text_length"] == 0
    assert signal["template_noise_ratio"] == 0.0
    assert "useful_text_signature" not in signal
    assert "near_duplicate_signature" not in signal
    assert signal["derived_metadata"] == {"leading_heading": "Useful title"}


def test_readability_signal_records_title_and_first_non_template_heading() -> None:
    html = (
        "<html><head><title>Deep archive field report</title></head>"
        "<body><nav><h2>Navigation label</h2></nav>"
        "<main><article>"
        "<h1>Useful article headline</h1>"
        "<p>This article body has enough focused prose to keep the readability signal meaningful.</p>"
        "</article></main></body></html>"
    )

    signal = readable_text.readability_signal(html)

    assert signal["derived_metadata"] == {
        "document_title": "Deep archive field report",
        "leading_heading": "Useful article headline",
    }


def test_readability_signal_records_useful_meta_fields() -> None:
    html = (
        "<html><head>"
        "<title>Fallback archive title</title>"
        "<meta name='description' content='A concise article summary for search and trial review.'>"
        "<meta name='author' content='Ada Lovelace'>"
        "<meta property='article:published_time' content='2026-05-17T13:45:00Z'>"
        "</head><body><main><article>"
        "<h1>Visible headline</h1>"
        "<p>This article body has enough useful prose to keep the readability signal meaningful.</p>"
        "</article></main></body></html>"
    )

    signal = readable_text.readability_signal(html)

    assert signal["derived_metadata"] == {
        "document_title": "Fallback archive title",
        "leading_heading": "Visible headline",
        "description": "A concise article summary for search and trial review.",
        "author": "Ada Lovelace",
        "published_time": "2026-05-17T13:45:00Z",
    }


def test_readability_signal_records_language_metadata_from_html_lang() -> None:
    html = (
        "<html lang='zh-Hans'><head><title>归档报告</title></head>"
        "<body><main><article><h1>归档报告</h1>"
        "<p>这段正文提供足够长的内容，用于搜索索引、试跑评审和未来的正文抽取质量判断。</p>"
        "</article></main></body></html>"
    )

    signal = readable_text.readability_signal(html)

    assert signal["derived_metadata"]["language"] == "zh-Hans"


def test_readability_signal_records_language_metadata_from_content_language_meta() -> None:
    html = (
        "<html><head>"
        "<meta http-equiv='content-language' content='en-US, fr-FR'>"
        "<meta property='og:locale' content='en_GB'>"
        "</head><body><main><article><h1>Field report</h1>"
        "<p>This article body has enough useful prose to keep language metadata meaningful.</p>"
        "</article></main></body></html>"
    )

    signal = readable_text.readability_signal(html)

    assert signal["derived_metadata"]["language"] == "en-US"


def test_readability_signal_rejects_template_navigation_only_html() -> None:
    html = (
        "<html><body>"
        "<nav>Home About Products Login</nav>"
        "<header>Site title</header>"
        "<aside class='related-links'>Related story Promo newsletter Share</aside>"
        "<footer>Terms Privacy Contact</footer>"
        "</body></html>"
    )

    assert callable(getattr(readable_text, "readability_signal", None))

    signal = readable_text.readability_signal(html)

    assert signal["is_probably_readable"] is False
    assert signal["text_length"] == 0
    assert signal["paragraph_count"] == 0
    assert signal["content_block_count"] == 0
    assert signal["score"] == 0
    assert signal["template_noise_text_length"] > 0
    assert signal["template_noise_ratio"] == 1.0


def test_readability_signal_preserves_surrogate_escaped_input_for_diagnostics() -> None:
    html = "<article><p>Useful body with a malformed byte: \udcff.</p></article>"

    signal = readable_text.readability_signal(html)

    assert signal["encoding_repair"] == "surrogateescape-preserved"
    assert page_text_views(html)[2] == signal
    assert signal["text_length"] > 0


def test_readability_signal_records_template_noise_ratio_for_mixed_html() -> None:
    html = (
        "<html><body>"
        "<script>tracking code should not count as visible template noise</script>"
        "<nav>Home Products Login</nav>"
        "<aside class='related-links'>Related Promo Share</aside>"
        "<main><article>"
        "<p>This useful article paragraph is long enough to be a meaningful content block.</p>"
        "</article></main>"
        "</body></html>"
    )

    signal = readable_text.readability_signal(html)

    assert signal["text_length"] == 78
    assert signal["template_noise_text_length"] == 39
    assert signal["template_noise_ratio"] == 0.333


def test_readability_signal_records_boilerpipe_inspired_text_block_density_without_raw_blocks() -> None:
    html = (
        "<html><body>"
        "<nav>Home Products Login</nav>"
        "<main><article>"
        "<h1>Launch report</h1>"
        "<p>The first useful paragraph has enough words to be treated as a candidate content block.</p>"
        "<p>The second useful paragraph gives generated crawler evaluation another dense text block.</p>"
        "<p>Short.</p>"
        "</article></main>"
        "<aside class='related-links'>Related Promo Share</aside>"
        "</body></html>"
    )

    signal = readable_text.readability_signal(html)

    assert signal["text_block_density_profile"] == {
        "profile": "boilerpipe-inspired-readable-text-block-density-v1",
        "algorithm": "shallow-text-block-length-and-token-density",
        "source": "readability_signal.content_blocks",
        "content_block_count": 4,
        "template_noise_block_count": 2,
        "candidate_content_block_count": 2,
        "short_block_count": 2,
        "max_block_text_length": 88,
        "average_block_text_length": 48.5,
        "average_block_word_count": 7.5,
        "limitations": [
            "block_density_evidence_only",
            "not_trained_boilerplate_classifier",
            "raw_block_text_not_returned",
        ],
    }
    assert "digest" not in repr(signal["text_block_density_profile"])
    assert "first useful paragraph" not in str(signal["text_block_density_profile"])


@pytest.mark.parametrize("value", ["", "  plain\n body  ", "plain < text", "plain > text", "word " * 30])
def test_plain_text_shortcut_keeps_text_and_counting_without_parsing(monkeypatch, value):
    def unwanted(_value):
        pytest.fail("plain text must not be parsed as HTML")

    monkeypatch.setattr(readable_text, "parse_html", unwanted)
    plain, label, signal = page_text_views(value)
    normalized = " ".join(value.split())
    assert plain == label == readable_text_preview(value) == value
    assert signal == readability_signal(value)
    assert signal["content_block_count"] == bool(normalized)
    assert signal["paragraph_count"] == (len(normalized) >= 80)
    assert signal["text_length"] == len(normalized)
    assert not any(signal["region_counts"].values())
    assert "derived_metadata" not in signal


def test_page_text_views_parses_once_and_preview_skips_density_work(monkeypatch):
    parse = readable_text.parse_html
    calls = []

    def counted(value):
        calls.append(value)
        return parse(value)

    def unwanted(*_args):
        pytest.fail("preview must not compute readability density")

    document = "<main><p>Useful body.</p></main>"
    monkeypatch.setattr(readable_text, "parse_html", counted)
    plain, label, signal = page_text_views(document)
    assert calls == [document]
    assert plain == label == "Useful body."
    assert signal["content_block_count"] == 1
    monkeypatch.setattr(readable_text, "_text_block_density_profile", unwanted)
    assert readable_text_preview(document) == plain


@pytest.mark.parametrize("head", [
    "<html><head><title>Archive title</title>",
    "<html><title>Archive title</title>",
])
def test_html5_implicit_head_boundaries_keep_title_out_of_body(head):
    body = (
        "<body><p>This article contains enough focused prose to recover readable content "
        "when the optional head tags are omitted.</p>"
        "<p>A second paragraph adds useful evidence for topic review and readability.</p></body></html>"
    )
    expected = page_text_views("<html><head><title>Archive title</title></head>" + body)
    actual = page_text_views(head + body)
    assert actual == expected
    assert "Archive title" not in actual[0]
    assert actual[1].startswith("Title: Archive title\nThis article")
    assert actual[2]["is_probably_readable"] is True


@pytest.mark.parametrize("markup", [
    "<main><p>{first}<p>{second}</main>",
    "<ul><li>{first}<li>{second}</ul>",
    "<table><tr><td>{first}<td>{second}</table>",
])
def test_html5_implicit_content_block_closures_restore_readability(markup):
    first = "The first useful paragraph contains enough natural language for a complete content block."
    second = "The second useful paragraph supplies additional evidence for topic classification and review."
    plain, label, signal = page_text_views(markup.format(first=first, second=second))
    assert plain == first + " " + second
    assert first in label and second in label
    assert signal["paragraph_count"] == signal["content_block_count"] == 2
    assert signal["text_block_density_profile"]["candidate_content_block_count"] == 2
    assert signal["is_probably_readable"] is True


def test_nested_content_blocks_assign_text_only_to_the_deepest_block():
    inner = "An inner paragraph contains enough useful words to be a candidate content block."
    _, _, signal = page_text_views(f"<ul><li>outer<p>{inner}</p>tail</li></ul>")
    profile = signal["text_block_density_profile"]
    assert signal["paragraph_count"] == signal["content_block_count"] == 2
    assert profile["candidate_content_block_count"] == 1
    assert profile["max_block_text_length"] == len(inner)
    assert profile["average_block_text_length"] == round((len(inner) + len("outer tail")) / 2, 3)


@pytest.mark.parametrize("tag", ["div", "aside"])
def test_html5_self_closing_nonvoid_tags_remain_open(tag):
    content = "<p>Text inside the still-open element.</p>Trailing text."
    assert page_text_views(f"<{tag}/>{content}") == page_text_views(f"<{tag}>{content}</{tag}>")
    if tag == "aside":
        assert readability_signal(f"<{tag}/>{content}")["text_length"] == 0


def test_html5_table_foster_parenting_orders_loose_text_before_cells():
    plain, label, signal = page_text_views(
        "<table>Before <tr><td>Cell</td></tr> After</table><p>End</p>"
    )
    assert plain == "Before After Cell End"
    assert label.index("After") < label.index("Cell") < label.index("End")
    assert signal["paragraph_count"] == signal["content_block_count"] == 2


def test_html5_ignores_nested_forms_in_region_counts():
    plain, _, signal = page_text_views("<form><form><p>Body</p></form></form>")
    assert plain == "Body"
    assert signal["region_counts"]["form"] == 1


def test_template_regions_are_traversed_and_capped_without_leaking_text(monkeypatch):
    monkeypatch.setattr(readable_text, "MAX_REGION_COUNT", 2)
    plain, label, signal = page_text_views(
        "<head><template><section>Hidden</section><section></section><section></section>"
        "<form></form></template></head><body><p>Visible</p></body>"
    )
    assert plain == label == "Visible"
    assert signal["region_counts"]["section"] == 2
    assert signal["region_counts"]["form"] == 1
    assert signal["content_block_count"] == 1


def test_comments_never_contribute_text_or_regions():
    plain, label, signal = page_text_views("<p>Before<!-- secret <section> -->After</p>")
    assert plain == label == "Before After"
    assert signal["text_length"] == len("Before After")
    assert signal["region_counts"]["section"] == 0


def test_nested_landmarks_count_noise_once_at_the_outermost_boundary():
    _, _, signal = page_text_views(
        "<nav>Outer<aside>Inner</aside>End</nav><footer>Footer</footer><p>Body</p>"
    )
    assert signal["template_noise_text_length"] == len("Outer Inner End Footer")
    assert signal["text_block_density_profile"]["template_noise_block_count"] == 2
    assert signal["text_length"] == len("Body")
    assert signal["region_counts"]["aside"] == 1


def test_metadata_uses_html_language_and_first_meta_but_concatenates_titles():
    plain, label, signal = page_text_views(
        '<html lang="zh-Hans"><head><title>First</title><title>Second</title>'
        '<meta name="language" content="en-US"><meta property="og:locale" content="fr_FR">'
        '<meta name="description" content="First summary">'
        '<meta property="og:description" content="Later summary"></head>'
        '<body><title>Body title</title><h1>Heading</h1></body></html>'
    )
    assert plain == "Body title Heading"
    assert label.startswith("Title: First Second Body title\n")
    assert signal["derived_metadata"] == {
        "document_title": "First Second Body title", "leading_heading": "Heading",
        "description": "First summary", "language": "zh-Hans",
    }


def test_deep_html_uses_iterative_enter_leave_traversal():
    document = "<div>" * 1_100 + "<p>Deep body.</p>" + "</div>" * 1_100
    plain, label, signal = page_text_views(document)
    assert plain == label == "Deep body."
    assert signal["paragraph_count"] == signal["content_block_count"] == 1
