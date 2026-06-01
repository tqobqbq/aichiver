from webarchiver.site_ai.site_structure import build_site_structure


def test_build_site_structure_extracts_dom_and_specialization_signals() -> None:
    html = """
    <html>
      <head><title>Forum thread</title></head>
      <body>
        <article class="post"><h2>First post</h2><time datetime="2026-05-12">Today</time></article>
        <article class="post"><h2>Second post</h2></article>
        <a rel="next" href="/thread/1?page=2">Next page</a>
        <form method="post" action="/login">
          <input type="text" name="username">
          <input type="password" name="password">
        </form>
      </body>
    </html>
    """

    result = build_site_structure({"url": "https://example.com/thread/1", "html": html})

    assert result["schema_version"] == "2026-05-12.1"
    assert result["source"] == "html"
    assert result["dom"]["tag_counts"]["article"] == 2
    assert result["dom"]["form_count"] == 1
    assert result["dom"]["link_count"] == 1
    assert result["repeated_blocks"] == [{"selector_hint": ".post", "count": 2}]
    assert result["pagination"]["has_next_link"] is True
    assert result["pagination"]["rel_next"] is True
    assert result["forms"] == [
        {
            "method": "post",
            "action": "/login",
            "input_types": ["text", "password"],
        }
    ]
    assert result["auth_wall"]["password_field"] is True
    assert "password_field" in result["auth_wall"]["risk_flags"]
    assert result["content_hints"]["has_article"] is True
    assert result["content_hints"]["has_time"] is True
    assert result["content_hints"]["heading_texts"] == ["First post", "Second post"]


def test_build_site_structure_detects_text_only_pagination_links() -> None:
    html = '<main><a href="/archive/page/2">Next</a></main>'

    result = build_site_structure({"url": "https://example.com/archive", "html": html})

    assert result["pagination"] == {
        "has_next_link": True,
        "rel_next": False,
        "link_texts": ["Next"],
    }
