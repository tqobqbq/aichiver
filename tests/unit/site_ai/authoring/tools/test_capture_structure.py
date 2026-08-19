from __future__ import annotations

from aichiver.site_ai.authoring.tools.capture_structure import (
    capture_structure_summary,
)


def test_capture_structure_projects_bounded_safe_discovery_hints() -> None:
    html = """
    <html lang="en">
      <head>
        <title>Alpha</title>
        <meta name="description" content="Alpha">
        <meta name="session-token" content="private-meta-canary">
        <link rel="canonical" href="/item?id=7&amp;token=private-query#part">
        <script id="__NEXT_DATA__" type="application/json">
          {
            "props": {
              "pageProps": {
                "items": [{"id": 12345, "api": "/api/items?cursor=2&token=private-json"}],
                "sessionToken": "private-state-canary"
              }
            }
          }
        </script>
      </head>
      <body>
        <a href="/item/12345?q=ok&amp;csrf=private-link">item</a>
        <img src="/media/cover.webp">
        <form action="/ajax/search?signature=private-form"></form>
      </body>
    </html>
    """

    summary = capture_structure_summary(
        html,
        base_url="https://example.test/start",
    )

    assert summary["title"] == "Alpha"
    assert summary["language"] == "en"
    assert summary["canonical_url"] == "https://example.test/item?id=7"
    assert summary["meta"] == {}
    assert summary["meta_aliases"] == {"title": ["description"]}
    assert "https://example.test/item/12345?q=ok" in summary["links"]
    assert "https://example.test/api/items?cursor=2" in summary["api_candidates"]
    assert summary["media_urls"] == ["https://example.test/media/cover.webp"]
    assert summary["form_actions"] == ["https://example.test/ajax/search"]
    assert "12345" in summary["numeric_identifier_samples"]

    scripts = summary["scripts"]
    assert len(scripts) == 1
    projection = scripts[0]["json"]
    assert projection["parse_status"] == "ok"
    assert "props.pageProps.items:array" in projection["schema_paths"]
    assert all("sessionToken" not in path for path in projection["schema_paths"])
    assert not any(
        canary in repr(summary)
        for canary in (
            "private-meta-canary",
            "private-query",
            "private-json",
            "private-state-canary",
            "private-link",
            "private-form",
        )
    )


def test_capture_structure_returns_stable_empty_shape_for_malformed_html() -> None:
    summary = capture_structure_summary(
        "<html><head><script id='__NEXT_DATA__'>{not-json",
        base_url="https://example.test/",
    )

    assert summary["title"] is None
    assert summary["links"] == []
    assert summary["script_summary"] == {
        "total": 0,
        "returned": 0,
        "state_carrier_total": 0,
        "state_carrier_returned": 0,
        "ordinary_returned": 0,
    }
    assert set(summary["truncated"]) == {"links", "media_urls", "meta", "scripts"}
