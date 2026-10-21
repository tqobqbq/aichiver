from aichiver.extract import readable_text
from aichiver.extract.readable_text import (
    page_text_views,
    readable_text_and_signal,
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

    preview, signal = readable_text_and_signal(html)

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

    assert signal["version"] == "2026-07-29.1"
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
