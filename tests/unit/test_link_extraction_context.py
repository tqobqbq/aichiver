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


def test_extract_links_uses_meaningful_ancestor_for_nested_context() -> None:
    html = """
    <main>
      <p>
        This article introduces
        <span><a href="/article/deep">deep
          topic context</a></span>
        for scoring.
      </p>
    </main>
    """

    links = extract_links("https://example.com/", html)

    assert links[0].anchor_text == "deep topic context"
    assert links[0].surrounding_text == "This article introduces deep topic context for scoring."
    assert len(links[0].surrounding_text or "") <= 500


def test_extract_links_includes_inline_wrapper_branch_context() -> None:
    html = '<main><p><span>before <a href="/x">link</a> after</span></p></main>'

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_includes_multilevel_inline_wrapper_context() -> None:
    html = '<main><p><span>before <em><a href="/x">link</a></em> after</span></p></main>'

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_includes_body_level_wrapper_context() -> None:
    html = '<body>before <span><a href="/x">link</a></span> after</body>'

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_includes_non_whitelisted_container_wrapper_context() -> None:
    html = '<div>before <span><a href="/x">link</a></span> after</div>'

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_excludes_body_level_page_chrome_from_wrapper_context() -> None:
    html = '<body><nav>Home</nav>before <span><a href="/topic">topic</a></span> after<footer>Copyright</footer></body>'

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "before topic after"


def test_extract_links_excludes_body_level_header_from_wrapper_context() -> None:
    html = '<body><header>Home</header>before <span><a href="/topic">topic</a></span> after</body>'

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "before topic after"


def test_extract_links_centers_long_context_window_around_anchor() -> None:
    prior_text = " ".join(f"prior{i}" for i in range(90))
    html = f"""
    <main>
      <p>{prior_text} <a href="/late">important anchor text</a> nearby trailing context for scoring.</p>
    </main>
    """

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text is not None
    assert len(links[0].surrounding_text) <= 500
    assert "important anchor text" in links[0].surrounding_text
    assert "nearby trailing context" in links[0].surrounding_text
    assert "prior0" not in links[0].surrounding_text


def test_extract_links_uses_actual_anchor_position_for_repeated_text() -> None:
    repeated_text = "important anchor text"
    prior_text = " ".join(f"prior{i}" for i in range(140))
    middle_text = " ".join(f"middle{i}" for i in range(60))
    html = f"""
    <main>
      <p>{prior_text} {repeated_text} appears earlier in plain text before the actual link. {middle_text}
      <a href="/real-link">{repeated_text}</a> REAL-LINK-CONTEXT after the real anchor.</p>
    </main>
    """

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text is not None
    assert "REAL-LINK-CONTEXT" in links[0].surrounding_text


def test_extract_links_detects_role_class_and_id_regions() -> None:
    html = """
    <body>
      <section role="navigation"><a href="/nav">Nav link</a></section>
      <aside><a href="/aside">Aside link</a></aside>
      <div class="right-sidebar"><a href="/side">Side link</a></div>
      <section id="user-comments"><p><a href="/comment">Comment link</a></p></section>
      <div class="related-articles"><a href="/related">Related link</a></div>
    </body>
    """

    links = extract_links("https://example.com/", html)

    assert [link.dom_region for link in links] == ["nav", "aside", "sidebar", "comment", "related"]


def test_extract_links_avoids_false_positive_region_substring_matches() -> None:
    html = """
    <body>
      <div class="maintainers"><a href="/maintainers">Maintainers</a></div>
      <div id="commentary"><a href="/commentary">Commentary</a></div>
      <section class="navy"><a href="/navy">Navy</a></section>
      <aside id="unrelatedness-score"><a href="/unrelatedness">Unrelatedness</a></aside>
    </body>
    """

    links = extract_links("https://example.com/", html)

    assert [link.dom_region for link in links] == ["body", "body", "body", "aside"]


def test_extract_links_prefers_landmark_ancestor_over_anchor_class() -> None:
    html = '<main><p><a class="footer-link" href="/inside-main">Inside main</a></p></main>'

    links = extract_links("https://example.com/", html)

    assert links[0].dom_region == "main"


def test_extract_links_uses_body_region_fallback() -> None:
    links = extract_links("https://example.com/", '<div><a href="/plain">Plain link</a></div>')

    assert links[0].dom_region == "body"


def test_extract_links_excludes_script_like_sibling_text_from_surrounding_text() -> None:
    html = """
    <main>
      <p>
        Before
        <script>window.__noise = "ignore me";</script>
        <style>.noise { color: red; }</style>
        <noscript>no js fallback</noscript>
        <template><span>template noise</span></template>
        <a href="/topic">Topic link</a>
        <script>console.log("after");</script>
        after
      </p>
    </main>
    """

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "Before Topic link after"


def test_extract_links_excludes_hidden_descendants_inside_visible_siblings() -> None:
    html = """
    <main>
      <p>
        <span>Before <script>window.__noise = "ignore me";</script> context</span>
        <a href="/topic">Topic link</a>
        <span>after <style>.noise { color: red; }</style> context</span>
      </p>
    </main>
    """

    links = extract_links("https://example.com/", html)

    assert links[0].surrounding_text == "Before context Topic link after context"


def test_compute_features_defaults_for_context_fields() -> None:
    features = compute_features("https://example.com/", "https://example.com/post/defaults")

    assert features.anchor_text is None
    assert features.surrounding_text is None
    assert features.dom_region is None
    assert features.source_page_score == 0


def test_extract_links_captures_title_and_aria_label() -> None:
    html = """
    <main>
      <p><a href="/a" title="Full Article Title">read</a>
         <a href="/b" aria-label="Open profile page">icon</a>
         <a href="/c">plain</a></p>
    </main>
    """

    links = extract_links("https://example.com/", html)

    assert links[0].title_text == "Full Article Title"
    assert links[1].title_text == "Open profile page"
    assert links[2].title_text is None


def test_extract_links_title_wins_over_aria_label() -> None:
    html = '<p><a href="/a" title="Title Attr" aria-label="Aria Attr">x</a></p>'

    links = extract_links("https://example.com/", html)

    assert links[0].title_text == "Title Attr"
