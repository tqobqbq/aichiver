from webarchiver.extract import readable_text
from webarchiver.extract.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR, readable_text_preview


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

    assert signal["version"] == "2026-07-20.1"
    assert signal["is_probably_readable"] is True
    assert signal["text_length"] >= 180
    assert signal["paragraph_count"] == 2
    assert signal["content_block_count"] >= 2
    assert signal["score"] >= 100
    assert signal["template_noise_text_length"] == 0
    assert signal["template_noise_ratio"] == 0.0
    assert signal["useful_text_signature"] == {
        "profile": "dragnet-inspired-readable-content-signature-v1",
        "algorithm": "sha256",
        "source": "readable_text_preview",
        "text_length": 262,
        "digest": "71ec92b15b2d9da062c1e513a61a09557acca6917478345ac33d44f2bcb6d400",
    }
    assert signal["near_duplicate_signature"] == {
        "profile": "simhash-inspired-readable-near-duplicate-signature-v1",
        "algorithm": "simhash64-token-frequency",
        "source": "readable_text_preview",
        "hash_bits": 64,
        "token_count": 44,
        "unique_token_count": 41,
        "fingerprint_hex": "803993989dde8dfb",
        "hamming_distance_from": None,
        "limitations": [
            "near_duplicate_evidence_only",
            "not_exact_content_hash",
            "not_deduplication_decision",
        ],
    }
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
    assert signal["useful_text_signature"]["digest"]
    assert signal["near_duplicate_signature"]["fingerprint_hex"]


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
        "candidate_block_digest_prefixes": [
            "bc534b076f23caae",
            "3b9ecf58c235664f",
        ],
        "limitations": [
            "block_density_evidence_only",
            "not_trained_boilerplate_classifier",
            "raw_block_text_not_returned",
        ],
    }
    assert "first useful paragraph" not in str(signal["text_block_density_profile"])


def test_readability_signal_includes_stable_useful_text_signature_ignoring_template_noise() -> None:
    first = (
        "<html><body><nav>Home Products Login</nav><main><article>"
        "<h1>Launch report</h1>"
        "<p>The same useful article body should hash from readable text, not from page chrome.</p>"
        "</article></main><footer>Terms Privacy</footer></body></html>"
    )
    second = (
        "<html><body><header>Different masthead and tracking labels</header><main><article>"
        "<h1>Launch report</h1>"
        "<p>The same useful article body should hash from readable text, not from page chrome.</p>"
        "</article></main><aside class='related-links'>Related stories</aside></body></html>"
    )
    changed = (
        "<html><body><main><article>"
        "<h1>Launch report</h1>"
        "<p>A changed useful article body should produce a different readable-text hash.</p>"
        "</article></main></body></html>"
    )

    first_signal = readable_text.readability_signal(first)
    second_signal = readable_text.readability_signal(second)
    changed_signal = readable_text.readability_signal(changed)

    assert first_signal["useful_text_signature"] == {
        "profile": "dragnet-inspired-readable-content-signature-v1",
        "algorithm": "sha256",
        "source": "readable_text_preview",
        "text_length": 96,
        "digest": "fc2e31e8dda9c64f53caaa27a4434b712ba75396da5eb00ac77194a917fedbca",
    }
    assert second_signal["useful_text_signature"] == first_signal["useful_text_signature"]
    assert changed_signal["useful_text_signature"]["digest"] != first_signal["useful_text_signature"]["digest"]


def test_readability_signal_includes_compact_near_duplicate_signature() -> None:
    first = (
        "<html><body><main><article>"
        "<h1>Launch report</h1>"
        "<p>The solar battery field report measured charge time, inverter efficiency, and overnight storage "
        "losses across repeated tests in cloudy weather.</p>"
        "</article></main></body></html>"
    )
    near_duplicate = (
        "<html><body><header>Updated masthead</header><main><article>"
        "<h1>Launch report updated</h1>"
        "<p>The solar battery field report measured charge time, inverter efficiency, and overnight storage "
        "losses across repeated tests during cloudy weather.</p>"
        "</article></main></body></html>"
    )

    first_signature = readable_text.readability_signal(first)["near_duplicate_signature"]
    near_signature = readable_text.readability_signal(near_duplicate)["near_duplicate_signature"]

    assert first_signature["profile"] == "simhash-inspired-readable-near-duplicate-signature-v1"
    assert first_signature["algorithm"] == "simhash64-token-frequency"
    assert first_signature["source"] == "readable_text_preview"
    assert first_signature["token_count"] >= 15
    assert isinstance(first_signature["fingerprint_hex"], str)
    assert len(first_signature["fingerprint_hex"]) == 16
    assert first_signature["hash_bits"] == 64
    assert first_signature["limitations"] == [
        "near_duplicate_evidence_only",
        "not_exact_content_hash",
        "not_deduplication_decision",
    ]
    assert near_signature["fingerprint_hex"] != first_signature["fingerprint_hex"]
    assert near_signature["hamming_distance_from"] is None
    assert (
        int(first_signature["fingerprint_hex"], 16) ^ int(near_signature["fingerprint_hex"], 16)
    ).bit_count() <= 8


def test_readable_text_extraction_descriptor_is_versioned() -> None:
    assert READABLE_TEXT_EXTRACTION_DESCRIPTOR["extractor"] == "webarchiver-readable-html-text-fallback"
    assert READABLE_TEXT_EXTRACTION_DESCRIPTOR["version"] == "2026-07-20.1"
    assert READABLE_TEXT_EXTRACTION_DESCRIPTOR["template_noise_policy"] == (
        "skip_script_style_noscript_template_head_title_record_basic_meta_language_hash_and_simhash_readable_text"
    )
    assert READABLE_TEXT_EXTRACTION_DESCRIPTOR["retention_policy"] == "diagnostic_response_only"
    assert READABLE_TEXT_EXTRACTION_DESCRIPTOR["content_indexing"] == "disabled"
    assert READABLE_TEXT_EXTRACTION_DESCRIPTOR["search_surface"] == "metadata_only_not_body_index"
