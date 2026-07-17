from webarchiver.site_ai.discovery import apex_of, classify, discover_css_urls, discover_urls, receive


def test_discover_urls_resolves_dedups_and_skips_non_http():
    html = (
        '<html><body><a href="/p/1">x</a><a href="#frag">y</a><a href="mailto:a@b">m</a>'
        '<img src="img/a.png"><link href="/s.css"><a href="/p/1">dup</a>'
        '<a href="https://other.com/z">o</a></body></html>'
    )
    urls = discover_urls(html, "https://shop.test/cat/")
    assert "https://shop.test/p/1" in urls
    assert "https://shop.test/cat/img/a.png" in urls
    assert "https://shop.test/s.css" in urls
    assert "https://other.com/z" in urls
    assert urls.count("https://shop.test/p/1") == 1
    assert not any("mailto" in u or "#frag" in u for u in urls)


def test_classify_content_type_fork():
    assert classify("https://x/a.html") == "html"
    assert classify("https://x/page") == "html"
    assert classify("https://x/s.css") == "css"
    assert classify("https://x/a.png") == "asset"
    assert classify("https://x/whatever", "text/css; charset=utf-8") == "css"
    assert classify("https://x/whatever", "image/png") == "asset"


def test_discover_css_urls_finds_imports_and_resources():
    css = '@import "base.css"; a{background:url(../img/bg.png)} @font-face{src:url("f.woff2")}'
    urls = discover_css_urls(css, "https://x/css/main.css")
    assert "https://x/css/base.css" in urls
    assert "https://x/img/bg.png" in urls
    assert "https://x/css/f.woff2" in urls


def test_receive_scope_single_owner_and_seen():
    ok = receive("https://shop.test/p/1", apex="shop.test", seen=set())
    assert ok["accept"] and ok["in_scope"] and ok["owner"] == "shop.test" and ok["kind"] == "html"
    off = receive("https://other.com/x", apex="shop.test")
    assert not off["accept"] and not off["in_scope"]
    dup = receive("https://shop.test/p/1", apex="shop.test", seen={"https://shop.test/p/1"})
    assert not dup["accept"]


def test_apex_of():
    assert apex_of("https://www.shop.test/x") == "shop.test"


def test_site_script_discover_and_receive_methods():
    from scripts.system.script_base import ScriptBase
    from webarchiver.candidate_discovery.config import cached_url_filter_policy
    from webarchiver.candidate_discovery.types import HtmlDiscoveryContext

    s = ScriptBase()
    context = HtmlDiscoveryContext(
        source_url="https://x/",
        html='<a href="/p">x</a>',
        source_page_score=0,
        topic_profile=None,
        policy=cached_url_filter_policy(),
    )
    candidates = s.extract_url_candidates(context)
    assert [candidate.url for candidate in candidates] == ["https://x/p"]
    assert s.receive_url("https://x/p", apex="x").resource_kind == "html"


def test_generated_template_binds_discover_and_receive():
    import ast

    from webarchiver.script_runtime.templates import render_script_template

    content = render_script_template("S", "webarchiver.capture.requests_capture.fetch_url", ["s_records"])
    assert "discover_urls = _SCRIPT.discover_urls" in content
    assert "receive_url = _SCRIPT.receive_url" in content
    ast.parse(content)
