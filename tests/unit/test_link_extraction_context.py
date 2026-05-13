from webarchiver.parsing.links import extract_links
from webarchiver.scoring.link_features import compute_features


def test_extract_links_returns_anchor_context_and_dom_region() -> None:
    html = """
    <html>
      <body>
        <main>
          <p>Read the <a href="/article/1" rel="bookmark">first article</a> for context.</p>
        </main>
        <footer>
          <a href="https://example.org/about">About</a>
        </footer>
      </body>
    </html>
    """

    links = extract_links("https://example.com/start", html)

    assert len(links) == 2
    assert links[0].source_url == "https://example.com/start"
    assert links[0].target_url == "https://example.com/article/1"
    assert links[0].raw_href == "/article/1"
    assert links[0].anchor_text == "first article"
    assert links[0].surrounding_text == "Read the first article for context."
    assert links[0].dom_region == "main"
    assert links[0].rel == "bookmark"
    assert links[1].target_url == "https://example.org/about"
    assert links[1].dom_region == "footer"


def test_compute_features_includes_context_fields() -> None:
    features = compute_features(
        "https://example.com/",
        "https://example.com/article/context",
        anchor_text="Context",
        surrounding_text="Read the Context article.",
        dom_region="main",
        source_page_score=42,
    )

    assert features.anchor_text == "Context"
    assert features.surrounding_text == "Read the Context article."
    assert features.dom_region == "main"
    assert features.source_page_score == 42
