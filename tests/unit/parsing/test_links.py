import pytest

from aichiver.parsing.html import parse_html
from aichiver.parsing.links import (
    MAX_ANCHOR_TEXT_LENGTH,
    MAX_ASSET_TEXT_LENGTH,
    MAX_CONTAINER_TEXT_LENGTH,
    MAX_CONTEXT_SIDE_LENGTH,
    MAX_SURROUNDING_TEXT_LENGTH,
    extract_document_references,
    srcset_url_spans,
)


def _html_links(base_url: str, html: str):
    return extract_document_references(base_url, parse_html(html)).html_links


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

    links = _html_links("https://example.com/start", html)

    assert len(links) == 2
    assert links[0].source_url == "https://example.com/start"
    assert links[0].target_url == "https://example.com/article/1"
    assert links[0].raw_href == "/article/1"
    assert links[0].anchor_text == "first article"
    assert links[0].surrounding_text == "Read the first article for context."
    assert links[0].dom.region == "main"
    assert links[0].dom.link_position == "only"
    assert links[0].dom.container_tag == "p"
    assert links[1].target_url == "https://example.org/about"
    assert links[1].dom.region == "footer"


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

    links = _html_links("https://example.com/", html)

    assert links[0].anchor_text == "deep topic context"
    assert links[0].surrounding_text == "This article introduces deep topic context for scoring."
    assert len(links[0].surrounding_text or "") <= 500


def test_extract_links_includes_inline_wrapper_branch_context() -> None:
    html = '<main><p><span>before <a href="/x">link</a> after</span></p></main>'

    links = _html_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_includes_multilevel_inline_wrapper_context() -> None:
    html = '<main><p><span>before <em><a href="/x">link</a></em> after</span></p></main>'

    links = _html_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_includes_body_level_wrapper_context() -> None:
    html = '<body>before <span><a href="/x">link</a></span> after</body>'

    links = _html_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_includes_non_whitelisted_container_wrapper_context() -> None:
    html = '<div>before <span><a href="/x">link</a></span> after</div>'

    links = _html_links("https://example.com/", html)

    assert links[0].surrounding_text == "before link after"


def test_extract_links_excludes_body_level_page_chrome_from_wrapper_context() -> None:
    html = '<body><nav>Home</nav>before <span><a href="/topic">topic</a></span> after<footer>Copyright</footer></body>'

    links = _html_links("https://example.com/", html)

    assert links[0].surrounding_text == "before topic after"


def test_extract_links_excludes_body_level_header_from_wrapper_context() -> None:
    html = '<body><header>Home</header>before <span><a href="/topic">topic</a></span> after</body>'

    links = _html_links("https://example.com/", html)

    assert links[0].surrounding_text == "before topic after"


def test_extract_links_centers_long_context_window_around_anchor() -> None:
    prior_text = " ".join(f"prior{i}" for i in range(90))
    html = f"""
    <main>
      <p>{prior_text} <a href="/late">important anchor text</a> nearby trailing context for scoring.</p>
    </main>
    """

    links = _html_links("https://example.com/", html)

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

    links = _html_links("https://example.com/", html)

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

    links = _html_links("https://example.com/", html)

    assert [link.dom.region for link in links] == ["nav", "aside", "sidebar", "comment", "related"]


@pytest.mark.parametrize("attributes, region", [
    ("role", "body"),
    ("id", "body"),
    ("class", "body"),
    ("role id class", "body"),
    ('role="" id="" class=""', "body"),
    ('role id class="sidebar"', "sidebar"),
    ('role class id="comments"', "comment"),
    ('role="navigation" id class', "nav"),
])
def test_valueless_region_attributes_preserve_links_context_and_landmark_fallback(attributes, region):
    links = _html_links(
        "https://example.com/",
        f'<div {attributes}>before <a href="/article">link</a> after</div>',
    )
    assert len(links) == 1
    assert links[0].target_url == "https://example.com/article"
    assert links[0].surrounding_text == "before link after"
    assert links[0].dom.region == region


def test_valueless_region_attributes_do_not_end_body_level_sibling_context():
    links = _html_links(
        "https://example.com/",
        '<body><span role id class>before</span> <span><a href="/article">link</a></span> after</body>',
    )
    assert links[0].surrounding_text == "before link after"
    assert links[0].dom.region == "body"


def test_extract_links_avoids_false_positive_region_substring_matches() -> None:
    html = """
    <body>
      <div class="maintainers"><a href="/maintainers">Maintainers</a></div>
      <div id="commentary"><a href="/commentary">Commentary</a></div>
      <section class="navy"><a href="/navy">Navy</a></section>
      <aside id="unrelatedness-score"><a href="/unrelatedness">Unrelatedness</a></aside>
    </body>
    """

    links = _html_links("https://example.com/", html)

    assert [link.dom.region for link in links] == ["body", "body", "body", "aside"]


def test_extract_links_prefers_landmark_ancestor_over_anchor_class() -> None:
    html = '<main><p><a class="footer-link" href="/inside-main">Inside main</a></p></main>'

    links = _html_links("https://example.com/", html)

    assert links[0].dom.region == "main"


def test_extract_links_marks_article_as_content_region() -> None:
    links = _html_links(
        "https://example.com/",
        '<article><p><a href="/story">Story</a></p></article>',
    )

    assert links[0].dom.region == "article"


def test_extract_links_uses_body_region_fallback() -> None:
    links = _html_links("https://example.com/", '<div><a href="/plain">Plain link</a></div>')

    assert links[0].dom.region == "body"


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

    links = _html_links("https://example.com/", html)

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

    links = _html_links("https://example.com/", html)

    assert links[0].surrounding_text == "Before context Topic link after context"


def test_extract_links_excludes_non_text_tags_inside_anchor() -> None:
    html = """
    <main>
      <p><a href="/topic">Visible <script>hidden script</script>
        <style>.hidden { color: red; }</style><span>anchor</span></a></p>
    </main>
    """

    links = _html_links("https://example.com/", html)

    assert links[0].anchor_text == "Visible anchor"
    assert links[0].surrounding_text == "Visible anchor"


def test_extract_links_excludes_text_from_non_page_text_ancestors() -> None:
    html = """
    <html>
      <head>
        <template><a href="/head-template">head template link</a></template>
      </head>
      <body>
        <main>
          <p>
            Before
            <noscript><a href="/noscript">noscript link</a></noscript>
            <template><a href="/template">template link</a></template>
            <a href="/visible">visible link</a>
            after
          </p>
        </main>
      </body>
    </html>
    """

    links = _html_links("https://example.com/", html)

    assert [link.raw_href for link in links] == [
        "/head-template",
        "/noscript",
        "/template",
        "/visible",
    ]
    assert [link.anchor_text for link in links] == [None, None, None, "visible link"]
    assert links[-1].surrounding_text == "Before visible link after"
    assert links[-1].dom.container_text_length_bucket == "1-39"


def test_extract_links_does_not_interpret_visibility_attributes_or_css() -> None:
    html = """
    <main>
      <p>
        <a hidden href="/hidden">hidden attribute</a>
        <a aria-hidden="true" href="/aria-hidden">aria attribute</a>
        <a style="display: none" href="/css-hidden">inline style</a>
        <a href="/plain">plain link</a>
      </p>
    </main>
    """

    links = _html_links("https://example.com/", html)

    assert [link.raw_href for link in links] == [
        "/hidden",
        "/aria-hidden",
        "/css-hidden",
        "/plain",
    ]
    assert [link.anchor_text for link in links] == [
        "hidden attribute",
        "aria attribute",
        "inline style",
        "plain link",
    ]
    assert [link.dom.link_position for link in links] == ["first", "middle", "middle", "last"]


def test_extract_links_ignores_non_visible_link_attributes() -> None:
    html = """
    <main>
      <p><a href="/a" title="Full Article Title">read</a>
         <a href="/b" aria-label="Open profile page">icon</a>
         <a href="/c">plain</a></p>
    </main>
    """

    links = _html_links("https://example.com/", html)

    assert [link.anchor_text for link in links] == ["read", "icon", "plain"]
    assert all(not hasattr(link, "title_text") for link in links)
    assert all(not hasattr(link, "rel") for link in links)


def test_extract_document_references_strictly_splits_html_and_assets() -> None:
    html = """
    <html>
      <head>
        <link rel="next" href="/page/2">
        <link rel="stylesheet" href="/site.css">
        <link rel="alternate" type="application/rss+xml" href="/feed.xml">
      </head>
      <body>
        <main>
          <a href="/story">Story</a>
          <area href="/map" alt="Map">
          <a download href="/report.pdf">Report</a>
          <a href="/photo.webp">Photo</a>
          <img src="/hero.png" srcset="/hero-2x.png 2x, /hero-3x.png 3x" alt="Hero">
          <script src="/app.js"></script>
          <iframe src="https://embed.example/frame"></iframe>
          <a href="mailto:ignored@example.com">Mail</a>
          <img src="data:image/gif;base64,ignored">
        </main>
      </body>
    </html>
    """

    references = extract_document_references("https://example.com/start", parse_html(html))

    assert [(link.element_tag, link.target_url) for link in references.html_links] == [
        ("link", "https://example.com/page/2"),
        ("a", "https://example.com/story"),
        ("area", "https://example.com/map"),
        ("iframe", "https://embed.example/frame"),
    ]
    assert [(asset.kind, asset.target_url) for asset in references.assets] == [
        ("stylesheet", "https://example.com/site.css"),
        ("attachment", "https://example.com/feed.xml"),
        ("attachment", "https://example.com/report.pdf"),
        ("image", "https://example.com/photo.webp"),
        ("image", "https://example.com/hero.png"),
        ("image", "https://example.com/hero-2x.png"),
        ("image", "https://example.com/hero-3x.png"),
        ("script", "https://example.com/app.js"),
    ]
    html_targets = {link.target_url for link in references.html_links}
    asset_targets = {asset.target_url for asset in references.assets}
    assert html_targets.isdisjoint(asset_targets)


@pytest.mark.parametrize("bad_url", ["https://bad？host/", "https://[broken/image.png"])
@pytest.mark.parametrize("evidence", [True, False])
def test_invalid_reference_does_not_discard_valid_page_links(bad_url, evidence):
    html = f"""
        <link rel="next" href="{bad_url}">
        <a href="{bad_url}">Invalid navigation</a>
        <img src="{bad_url}">
        <a href="../story">Story</a>
        <a href="https://例え.テスト/作品">Unicode host</a>
        <img src="/cover.png">
    """

    references = extract_document_references(
        "https://example.com/category/", parse_html(html), evidence=evidence,
    )

    assert [link.target_url for link in references.html_links] == [
        "https://example.com/story", "https://例え.テスト/作品",
    ]
    assert [asset.target_url for asset in references.assets] == [
        "https://example.com/cover.png",
    ]


def test_reference_extraction_does_not_hide_unrelated_program_errors(monkeypatch):
    import aichiver.parsing.links as module

    def broken_join(*args):
        raise RuntimeError("unrelated parser defect")

    monkeypatch.setattr(module, "urljoin", broken_join)

    with pytest.raises(RuntimeError, match="unrelated parser defect"):
        extract_document_references("https://example.com/", parse_html('<a href="/story">Story</a>'))


@pytest.mark.parametrize("tag", ["img", "source"])
@pytest.mark.parametrize("srcset, expected", [
    ("data:image/png;base64,iVBORw0KGgo", []),
    ("data:image/png;base64,iVBORw0KGgo 1x, /large.png 2x", ["/large.png"]),
    ("data:image/svg+xml,%3Csvg%3E,a,b%3C/svg%3E, /large.png", ["/large.png"]),
    ("/small.png, /large.png,", ["/small.png", "/large.png"]),
    ("/crop,small.png 1x, /crop,large.png 2x", ["/crop,small.png", "/crop,large.png"]),
    ("/one.png,/two.png", ["/one.png,/two.png"]),
    (",, \t/small.png\t1x,\n/large.png\r\n2x,\f/wide.png 640w", [
        "/small.png", "/large.png", "/wide.png",
    ]),
    ("/image.png future(a,b), /large.png 2x", ["/image.png", "/large.png"]),
    ("/non\u00a0breaking.png 1x", ["/non\u00a0breaking.png"]),
    (" ,\t,\n ", []),
])
def test_srcset_keeps_url_commas_and_skips_complete_descriptors(tag, srcset, expected):
    references = extract_document_references(
        "https://example.com/start", parse_html(f'<{tag} srcset="{srcset}">'),
    )

    assert [asset.raw_reference for asset in references.assets] == expected
    assert [asset.target_url for asset in references.assets] == [
        "https://example.com" + path for path in expected
    ]
    assert not references.html_links


@pytest.mark.parametrize("srcset, expected", [
    ("data:image/png;base64,iVBORw0KGgo 1x, /large.png 2x", ["data:image/png;base64,iVBORw0KGgo", "/large.png"]),
    ("data:image/svg+xml,%3Csvg%3E,a,b%3C/svg%3E, /large.png", ["data:image/svg+xml,%3Csvg%3E,a,b%3C/svg%3E", "/large.png"]),
    ("/small.png, /large.png,", ["/small.png", "/large.png"]),
    ("/crop,small.png 1x, /crop,large.png 2x", ["/crop,small.png", "/crop,large.png"]),
    ("/one.png,/two.png", ["/one.png,/two.png"]),
    (",, \t/small.png\t1x,\n/large.png\r\n2x,\f/wide.png 640w", ["/small.png", "/large.png", "/wide.png"]),
    ("/image.png future(a,b), /large.png 2x", ["/image.png", "/large.png"]),
    ("/non breaking.png 1x", ["/non breaking.png"]),
    (" ,\t,\n ", []),
])
def test_srcset_url_spans_keep_exact_url_ranges_without_filtering(srcset, expected):
    ranges = list(srcset_url_spans(srcset))
    assert [srcset[start:end] for start, end in ranges] == expected
    assert ranges == [(srcset.index(url), srcset.index(url) + len(url)) for url in expected]


def test_srcset_url_spans_keep_duplicate_urls_and_leave_descriptors_outside_ranges():
    value = "/a.png 1x, /a.png future(a,b), /b.png 640w"
    ranges = list(srcset_url_spans(value))
    assert ranges == [(0, 6), (11, 17), (31, 37)]
    rewritten = []
    previous = 0
    for index, (start, end) in enumerate(ranges):
        rewritten.extend((value[previous:start], f"/replay/{index}"))
        previous = end
    rewritten.append(value[previous:])
    assert "".join(rewritten) == "/replay/0 1x, /replay/1 future(a,b), /replay/2 640w"


def test_long_inline_srcset_image_never_becomes_a_relative_http_url():
    # The live page contained a 133,766-character inline PNG in srcset.
    payload = "iVBORw0KGgo" + "A" * 133_734 + "="
    html = f'<img srcset="data:image/png;base64,{payload} 1x, /fallback.png 2x">'

    references = extract_document_references("http://tohoichi.fc2web.com/top.htm", parse_html(html))

    assert [(asset.raw_reference, asset.target_url) for asset in references.assets] == [
        ("/fallback.png", "http://tohoichi.fc2web.com/fallback.png"),
    ]
    assert not references.html_links


def test_extracted_reference_text_and_dom_evidence_are_bounded() -> None:
    before = "before " * 300
    anchor = "Ａ" * 500
    alt = "asset " * 200
    html = (
        "<main><section><div><p>"
        f"{before}<a href='/story'>{anchor}</a> after"
        f"<a download href='/report.pdf' title='{alt}'>Report</a>"
        "</p></div></section></main>"
    )

    references = extract_document_references("https://example.com/", parse_html(html))
    link = references.html_links[0]
    asset = references.assets[0]

    assert len(link.anchor_text or "") <= MAX_ANCHOR_TEXT_LENGTH
    assert len(link.left_context or "") <= MAX_CONTEXT_SIDE_LENGTH
    assert len(link.right_context or "") <= MAX_CONTEXT_SIDE_LENGTH
    assert len(link.surrounding_text or "") <= MAX_SURROUNDING_TEXT_LENGTH
    assert len(link.container_text or "") <= MAX_CONTAINER_TEXT_LENGTH
    assert link.dom.tag_path == ("main", "section", "div", "p", "a")
    assert len(asset.semantic_text or "") <= MAX_ASSET_TEXT_LENGTH
    assert len(asset.surrounding_text or "") <= MAX_SURROUNDING_TEXT_LENGTH
    assert len(asset.dom.tag_path) <= 5


def test_url_only_discovery_preserves_targets_without_collecting_any_evidence(monkeypatch):
    from aichiver.parsing import links as module

    document = parse_html(
        '<p>Before <a href="../story">Story</a> after <img src="/image.png" alt="Photo">'
        '<a href="/guide.pdf" download>River guide</a><script src="/main.js"></script></p>'
    )
    full = extract_document_references("https://example.com/start/", document)
    joins = []
    resolve = module.urljoin

    def joined(base, raw):
        joins.append(raw)
        return resolve(base, raw)

    def unwanted(*_args, **_kwargs):
        pytest.fail("URL-only discovery must not collect text, context or DOM evidence")

    monkeypatch.setattr(module, "urljoin", joined)
    for name in ("_context_evidence", "_asset_semantic_text", "_surrounding_text", "_link_dom_context", "_dom_region"):
        monkeypatch.setattr(module, name, unwanted)
    references = extract_document_references("https://example.com/start/", document, evidence=False)

    assert [(type(item), item.target_url) for item in references.ordered] == [
        (type(item), item.target_url) for item in full.ordered
    ]
    link = references.html_links[0]
    assert link.dom is link.anchor_text is link.surrounding_text is None
    assert link.left_context is link.right_context is link.container_text is None
    assert all(asset.semantic_text is asset.surrounding_text is asset.dom is None for asset in references.assets)
    assert [asset.presentation_dependency for asset in references.assets] == [True, False, True]
    assert joins == ["../story", "/image.png", "/guide.pdf", "/main.js"]


def test_presentation_dependencies_never_compute_text_or_dom_evidence(monkeypatch):
    from aichiver.parsing import links as module

    def unwanted(*_args, **_kwargs):
        pytest.fail("presentation dependencies must not collect semantic or DOM evidence")

    for name in ("_asset_semantic_text", "_surrounding_text", "_link_dom_context", "_dom_region"):
        monkeypatch.setattr(module, name, unwanted)
    references = extract_document_references("https://example.com/", parse_html(
        '<link rel="stylesheet" href="/site.css"><main>'
        '<figure><img src="/a.jpg" alt="river"><figcaption>Caption</figcaption></figure>'
        '<script src="/main.js"></script><audio src="/sound.mp3"></audio></main>'
    ))
    assert len(references.assets) == 4
    assert all(asset.presentation_dependency for asset in references.assets)
    assert all(asset.semantic_text is asset.surrounding_text is asset.dom is None for asset in references.assets)



def test_context_stops_at_its_character_budget_and_reuses_identical_container(monkeypatch):
    from aichiver.parsing import links as module

    document = parse_html(
        '<p><span>DISTANT BEFORE</span><b>' + 'left ' * 120 + '</b>'
        '<a href="/story">Topic</a><i>' + 'right ' * 120 + '</i><span>DISTANT AFTER</span></p>'
    )
    normalized = module._normalized_or_none
    seen = []

    def normalize(text):
        assert "DISTANT" not in (text or "")
        seen.append(text)
        return normalized(text)

    monkeypatch.setattr(module, "_normalized_or_none", normalize)
    left, right, surrounding, container = module._context_evidence(document.css_first("a"), "Topic")

    assert left.endswith("left") and right.startswith("right")
    assert surrounding == container and "Topic" in surrounding
    assert seen.count('left ' * 120) == seen.count('right ' * 120) == 1


def test_empty_anchor_preserves_leading_surrounding_and_nearest_left_context():
    before = "first " + "middle " * 100 + "nearest"
    link = extract_document_references(
        "https://example.com/", parse_html(f'<p>{before}<a href="/story"></a> after</p>'),
    ).html_links[0]

    assert link.surrounding_text == before[:MAX_SURROUNDING_TEXT_LENGTH].rstrip()
    assert link.container_text == link.surrounding_text
    assert link.left_context == before[-MAX_CONTEXT_SIDE_LENGTH:].strip()
    assert link.right_context == "after"


@pytest.mark.parametrize("container", ["b", "font", "label"])
def test_dom_context_bounds_nonstandard_container_tags(container):
    link = _html_links(
        "https://example.com/", f'<body><{container}><a href="/story">Story</a></{container}></body>',
    )[0]
    assert link.dom.container_tag == "other"
    assert link.dom.tag_path == ("body", "other", "a")


def test_head_navigation_keeps_bounded_container_and_tag_path():
    link = _html_links("https://example.com/", '<head><link rel="next" href="/next"></head>')[0]
    assert link.dom.container_tag == "other"
    assert link.dom.tag_path == ("other", "other")
