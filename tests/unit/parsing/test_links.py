import pytest

from aichiver.parsing.html import parse_html
from aichiver.parsing.links import (
    MAX_ANCHOR_TEXT_LENGTH,
    MAX_ASSET_TEXT_LENGTH,
    extract_document_references,
    srcset_url_spans,
)


def _html_links(base_url: str, html: str):
    return extract_document_references(base_url, parse_html(html)).html_links


def test_extract_links_excludes_non_text_tags_inside_anchor() -> None:
    html = """
    <main>
      <p><a href="/topic">Visible <script>hidden script</script>
        <style>.hidden { color: red; }</style><span>anchor</span></a></p>
    </main>
    """

    links = _html_links("https://example.com/", html)

    assert links[0].anchor_text == "Visible anchor"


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


def test_extracted_reference_text_is_bounded() -> None:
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

    assert 0 < len(link.anchor_text or "") <= MAX_ANCHOR_TEXT_LENGTH
    assert 0 < len(asset.semantic_text or "") <= MAX_ASSET_TEXT_LENGTH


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
        pytest.fail("URL-only discovery must not collect text")

    monkeypatch.setattr(module, "urljoin", joined)
    for name in ("_asset_semantic_text", "_structural_page_text"):
        monkeypatch.setattr(module, name, unwanted)
    references = extract_document_references("https://example.com/start/", document, evidence=False)

    assert [(type(item), item.target_url) for item in references.ordered] == [
        (type(item), item.target_url) for item in full.ordered
    ]
    assert references.html_links[0].anchor_text is None
    assert all(asset.semantic_text is None for asset in references.assets)
    assert [asset.presentation_dependency for asset in references.assets] == [True, False, True]
    assert joins == ["../story", "/image.png", "/guide.pdf", "/main.js"]


def test_presentation_dependencies_never_compute_text(monkeypatch):
    from aichiver.parsing import links as module

    def unwanted(*_args, **_kwargs):
        pytest.fail("presentation dependencies must not collect semantic text")

    monkeypatch.setattr(module, "_asset_semantic_text", unwanted)
    references = extract_document_references("https://example.com/", parse_html(
        '<link rel="stylesheet" href="/site.css"><main>'
        '<figure><img src="/a.jpg" alt="river"><figcaption>Caption</figcaption></figure>'
        '<script src="/main.js"></script><audio src="/sound.mp3"></audio></main>'
    ))
    assert len(references.assets) == 4
    assert all(asset.presentation_dependency for asset in references.assets)
    assert all(asset.semantic_text is None for asset in references.assets)


