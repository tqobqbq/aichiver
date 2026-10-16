from __future__ import annotations

from aichiver.learning.discovery.asset_scoring import score_asset
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.parsing.links import extract_document_references


def _assets(html: str):
    return extract_document_references("https://example.com/", html).assets


def test_replay_critical_assets_score_without_page_topic_value() -> None:
    stylesheet, script = _assets(
        '<link rel="stylesheet" href="/site.css"><script src="/app.js"></script>'
    )

    css_score = score_asset(stylesheet, source_direct_score=0)
    script_score = score_asset(script, source_direct_score=0)

    assert css_score == 57
    assert script_score == 49


def test_asset_semantics_and_keywords_separate_content_from_navigation_chrome() -> None:
    content, chrome = _assets(
        """
        <main><figure><img src="/content.png" alt="River archive plate">
          <figcaption>Flood plain map</figcaption></figure></main>
        <nav><img src="/icon.png" alt="Menu"></nav>
        """
    )
    matcher = KeywordMatcherSnapshot(
        version="terms-1",
        primary_terms=("river archive",),
        approved_terms=("flood plain",),
    )

    content_score = score_asset(
        content,
        source_direct_score=80,
        matcher=matcher,
    )
    chrome_score = score_asset(
        chrome,
        source_direct_score=80,
        matcher=matcher,
    )

    assert content.semantic_text == "River archive plate Flood plain map"
    assert content_score > chrome_score
    assert content_score - score_asset(content, source_direct_score=80) == 20


def test_asset_score_is_deterministic_and_clamped() -> None:
    (video,) = _assets('<main><video src="/movie.mp4"></video></main>')

    first = score_asset(video, source_direct_score=500)
    second = score_asset(video, source_direct_score=100)
    assert first == second
    assert 0 <= first <= 100
