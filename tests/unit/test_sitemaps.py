from __future__ import annotations

import gzip
from datetime import UTC, datetime

from webarchiver.scheduler.sitemaps import parse_robots_sitemaps, parse_sitemap, sitemap_refresh_capacity_plan


def test_sitemap_refresh_capacity_plan_sizes_recursive_index_refresh_without_raw_urls() -> None:
    result = sitemap_refresh_capacity_plan(
        expected_site_count=10_000_000,
        average_root_sitemap_refs_per_site=2.0,
        average_child_sitemaps_per_index=8.0,
        average_url_entries_per_sitemap=5_000,
        refresh_interval_seconds=86_400,
        average_sitemap_fetch_bytes=65_536,
        average_refresh_row_bytes=192,
        shard_count=4096,
        max_index_depth=2,
    )

    assert result == {
        "profile": "crawler-commons-inspired-sitemap-refresh-capacity-plan-v1",
        "source": "scheduler.sitemaps.sitemap_refresh_capacity_plan",
        "sitemap_discovery_model": "robots_sitemap_refs_plus_recursive_sitemap_index_children",
        "expected_site_count": 10_000_000,
        "average_root_sitemap_refs_per_site": 2.0,
        "average_child_sitemaps_per_index": 8.0,
        "average_url_entries_per_sitemap": 5_000,
        "max_index_depth": 2,
        "refresh_interval_seconds": 86_400,
        "estimated_root_sitemap_ref_count": 20_000_000,
        "estimated_child_sitemap_ref_count": 160_000_000,
        "estimated_total_sitemap_fetch_count": 180_000_000,
        "estimated_candidate_url_count_per_refresh": 800_000_000_000,
        "estimated_refresh_fetches_per_second": 2083.333,
        "average_sitemap_fetch_bytes": 65_536,
        "estimated_sitemap_fetch_bytes_per_refresh": 11_796_480_000_000,
        "estimated_sitemap_fetch_gibibytes_per_refresh": 10986.328,
        "average_refresh_row_bytes": 192,
        "estimated_refresh_row_bytes": 34_560_000_000,
        "estimated_refresh_row_gibibytes": 32.187,
        "sharding": {
            "shard_count": 4096,
            "partition_key": "sitemap_url_host_hash_plus_refresh_bucket",
            "estimated_sitemap_fetches_per_shard": 43_946,
            "estimated_candidate_urls_per_shard": 195_312_500,
            "estimated_refresh_row_bytes_per_shard": 8_437_632,
            "estimated_refresh_row_mibibytes_per_shard": 8.047,
        },
        "refresh_row_shape": {
            "keys": ["sitemap_url_hash", "refresh_bucket", "sitemap_depth"],
            "values": [
                "sitemap_kind",
                "lastmod_bucket",
                "etag_digest_prefix",
                "content_digest_prefix",
                "candidate_url_count_bucket",
                "warning_count_bucket",
                "parent_sitemap_hash_prefix",
            ],
            "raw_sitemap_url_persisted": False,
            "raw_candidate_urls_persisted": False,
            "payload_bytes_persisted": False,
        },
        "scheduler_contract": {
            "root_sources": ["robots_txt_sitemap_directives", "operator_seeded_sitemap_refs"],
            "index_policy": "bounded_same_site_recursive_sitemap_index_refresh",
            "url_entry_policy": "emit_sitemap_url_candidates_to_frontier_ingest_after_topic_and_scope_review",
            "recrawl_signal": "lastmod_change_or_content_digest_change_before_url_candidate_emit",
            "scope_policy": "same_scheme_same_host_index_children_then_url_entry_location_scope",
        },
        "limitations": [
            "capacity_plan_only",
            "not_sitemap_fetcher",
            "not_recursive_sitemap_runtime",
            "not_network_request",
            "not_frontier_enqueue",
            "not_url_seen_store",
            "not_topic_scoring_runtime",
            "not_host_budget_mutation",
            "raw_sitemap_urls_not_returned",
            "raw_candidate_urls_not_returned",
            "payload_bytes_not_read",
        ],
    }


def test_sitemap_refresh_capacity_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_site_count": 0},
        {"average_root_sitemap_refs_per_site": 0},
        {"average_child_sitemaps_per_index": -0.1},
        {"average_url_entries_per_sitemap": 0},
        {"refresh_interval_seconds": 0},
        {"average_sitemap_fetch_bytes": 0},
        {"average_refresh_row_bytes": 0},
        {"shard_count": 0},
        {"max_index_depth": -1},
    ]

    for kwargs in invalid_kwargs:
        try:
            sitemap_refresh_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_parse_xml_urlset_extracts_frontier_hints() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://example.com/thread/1?tag=a&amp;sort=new</loc>
            <lastmod>2026-05-17</lastmod>
            <changefreq>daily</changefreq>
            <priority>0.8</priority>
          </url>
          <url>
            <loc>https://example.com/archive/old</loc>
            <changefreq>never</changefreq>
          </url>
        </urlset>
        """,
    )

    assert result.kind == "urlset"
    assert result.sitemap_urls == []
    assert [entry.url for entry in result.urls] == [
        "https://example.com/thread/1?tag=a&sort=new",
        "https://example.com/archive/old",
    ]
    assert result.urls[0].lastmod == datetime(2026, 5, 17, tzinfo=UTC)
    assert result.urls[0].changefreq == "daily"
    assert result.urls[0].revisit_hint == "normal"
    assert result.urls[0].priority == 0.8
    assert result.urls[0].priority_hint == 80
    assert result.urls[1].changefreq == "never"
    assert result.urls[1].revisit_hint == "rare"
    assert result.urls[1].priority_hint is None


def test_parse_xml_urlset_maps_changefreq_to_revisit_hint() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://example.com/live</loc><changefreq>always</changefreq></url>
          <url><loc>https://example.com/hourly</loc><changefreq>hourly</changefreq></url>
          <url><loc>https://example.com/daily</loc><changefreq>daily</changefreq></url>
          <url><loc>https://example.com/weekly</loc><changefreq>weekly</changefreq></url>
          <url><loc>https://example.com/monthly</loc><changefreq>monthly</changefreq></url>
          <url><loc>https://example.com/yearly</loc><changefreq>yearly</changefreq></url>
          <url><loc>https://example.com/archive</loc><changefreq>never</changefreq></url>
        </urlset>
        """,
    )

    assert [(entry.changefreq, entry.revisit_hint) for entry in result.urls] == [
        ("always", "rapid"),
        ("hourly", "rapid"),
        ("daily", "normal"),
        ("weekly", "normal"),
        ("monthly", "slow"),
        ("yearly", "slow"),
        ("never", "rare"),
    ]


def test_parse_xml_urlset_accepts_utf8_bom() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""\xef\xbb\xbf<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://example.com/thread/1</loc>
            <lastmod>2026-05-17</lastmod>
          </url>
        </urlset>
        """,
    )

    assert result.kind == "urlset"
    assert [entry.url for entry in result.urls] == ["https://example.com/thread/1"]
    assert result.urls[0].lastmod == datetime(2026, 5, 17, tzinfo=UTC)
    assert result.warnings == []


def test_parse_xml_urlset_drops_urls_outside_sitemap_scope() -> None:
    result = parse_sitemap(
        "https://example.com/catalog/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://example.com/catalog/item-1</loc></url>
          <url><loc>https://example.com/blog/post-1</loc></url>
          <url><loc>http://example.com/catalog/item-2</loc></url>
          <url><loc>https://other.example/catalog/item-3</loc></url>
        </urlset>
        """,
    )

    assert [entry.url for entry in result.urls] == ["https://example.com/catalog/item-1"]
    assert result.warnings == [
        "dropped out-of-scope sitemap URL: https://example.com/blog/post-1",
        "dropped out-of-scope sitemap URL: http://example.com/catalog/item-2",
        "dropped out-of-scope sitemap URL: https://other.example/catalog/item-3",
    ]


def test_parse_xml_urlset_warns_for_missing_loc() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><lastmod>2026-05-17</lastmod></url>
        </urlset>
        """,
    )

    assert result.kind == "urlset"
    assert result.urls == []
    assert result.warnings == ["ignored sitemap url entry without loc"]


def test_parse_xml_urlset_deduplicates_urls_and_keeps_first_hints() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://example.com/thread/1</loc>
            <lastmod>2026-05-17</lastmod>
            <changefreq>daily</changefreq>
            <priority>0.8</priority>
          </url>
          <url>
            <loc>https://example.com/thread/1</loc>
            <lastmod>2026-05-18</lastmod>
            <changefreq>hourly</changefreq>
            <priority>0.2</priority>
          </url>
        </urlset>
        """,
    )

    assert [entry.url for entry in result.urls] == ["https://example.com/thread/1"]
    assert result.urls[0].lastmod == datetime(2026, 5, 17, tzinfo=UTC)
    assert result.urls[0].changefreq == "daily"
    assert result.urls[0].priority_hint == 80


def test_parse_xml_urlset_warns_for_invalid_frontier_hints() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://example.com/thread/1</loc>
            <changefreq>sometimes</changefreq>
            <priority>1.5</priority>
          </url>
          <url>
            <loc>https://example.com/thread/2</loc>
            <priority>high</priority>
          </url>
        </urlset>
        """,
    )

    assert [entry.url for entry in result.urls] == [
        "https://example.com/thread/1",
        "https://example.com/thread/2",
    ]
    assert result.urls[0].changefreq is None
    assert result.urls[0].priority is None
    assert result.urls[0].priority_hint is None
    assert result.urls[1].priority is None
    assert result.urls[1].priority_hint is None
    assert result.warnings == [
        "ignored invalid sitemap changefreq for https://example.com/thread/1: sometimes",
        "ignored invalid sitemap priority for https://example.com/thread/1: 1.5",
        "ignored invalid sitemap priority for https://example.com/thread/2: high",
    ]


def test_parse_xml_urlset_warns_for_non_finite_priority() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://example.com/thread/1</loc>
            <priority>NaN</priority>
          </url>
        </urlset>
        """,
    )

    assert [entry.url for entry in result.urls] == ["https://example.com/thread/1"]
    assert result.urls[0].priority is None
    assert result.urls[0].priority_hint is None
    assert result.warnings == [
        "ignored invalid sitemap priority for https://example.com/thread/1: NaN",
    ]


def test_parse_xml_urlset_warns_for_invalid_lastmod() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://example.com/thread/1</loc>
            <lastmod>not-a-date</lastmod>
          </url>
        </urlset>
        """,
    )

    assert [entry.url for entry in result.urls] == ["https://example.com/thread/1"]
    assert result.urls[0].lastmod is None
    assert result.warnings == [
        "ignored invalid sitemap lastmod for https://example.com/thread/1: not-a-date",
    ]


def test_parse_sitemap_index_extracts_child_sitemap_refs() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap-index.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap>
            <loc>https://example.com/sitemap-posts.xml</loc>
            <lastmod>2026-05-17T10:30:00Z</lastmod>
          </sitemap>
          <sitemap>
            <loc>https://example.com/sitemap-pages.xml</loc>
          </sitemap>
        </sitemapindex>
        """,
    )

    assert result.kind == "sitemapindex"
    assert result.urls == []
    assert [entry.url for entry in result.sitemap_urls] == [
        "https://example.com/sitemap-posts.xml",
        "https://example.com/sitemap-pages.xml",
    ]
    assert result.sitemap_urls[0].lastmod == datetime(2026, 5, 17, 10, 30, tzinfo=UTC)


def test_parse_sitemap_index_accepts_child_sitemaps_elsewhere_on_same_site() -> None:
    result = parse_sitemap(
        "https://example.com/sitemaps/index.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap>
            <loc>https://example.com/sitemap-posts.xml</loc>
          </sitemap>
          <sitemap>
            <loc>https://example.com/news/sitemap.xml</loc>
          </sitemap>
        </sitemapindex>
        """,
    )

    assert result.kind == "sitemapindex"
    assert [entry.url for entry in result.sitemap_urls] == [
        "https://example.com/sitemap-posts.xml",
        "https://example.com/news/sitemap.xml",
    ]
    assert result.warnings == []


def test_parse_sitemap_index_warns_for_missing_child_loc() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap-index.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap><lastmod>2026-05-17</lastmod></sitemap>
        </sitemapindex>
        """,
    )

    assert result.kind == "sitemapindex"
    assert result.sitemap_urls == []
    assert result.warnings == ["ignored sitemap index entry without loc"]


def test_parse_sitemap_index_ignores_url_hints_on_child_sitemap_refs() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap-index.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap>
            <loc>https://example.com/sitemap-posts.xml</loc>
            <lastmod>2026-05-17T10:30:00Z</lastmod>
            <changefreq>daily</changefreq>
            <priority>0.9</priority>
          </sitemap>
        </sitemapindex>
        """,
    )

    assert [entry.url for entry in result.sitemap_urls] == ["https://example.com/sitemap-posts.xml"]
    assert result.sitemap_urls[0].lastmod == datetime(2026, 5, 17, 10, 30, tzinfo=UTC)
    assert result.sitemap_urls[0].changefreq is None
    assert result.sitemap_urls[0].priority is None
    assert result.sitemap_urls[0].priority_hint is None
    assert result.warnings == [
        "ignored sitemap index changefreq for https://example.com/sitemap-posts.xml: daily",
        "ignored sitemap index priority for https://example.com/sitemap-posts.xml: 0.9",
    ]


def test_parse_text_sitemap_extracts_absolute_urls_only() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.txt",
        b"""
        https://example.com/thread/1
        /relative-path
        not-a-url
        https://example.com/thread/2
        """,
        content_type="text/plain",
    )

    assert result.kind == "text"
    assert [entry.url for entry in result.urls] == [
        "https://example.com/thread/1",
        "https://example.com/thread/2",
    ]
    assert result.warnings == [
        "ignored non-absolute sitemap URL: /relative-path",
        "ignored non-absolute sitemap URL: not-a-url",
    ]


def test_parse_gzip_xml_sitemap_extracts_url_entries() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml.gz",
        gzip.compress(
            b"""<?xml version="1.0" encoding="UTF-8"?>
            <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
              <url>
                <loc>https://example.com/thread/1</loc>
                <lastmod>2026-05-17T10:30:00Z</lastmod>
                <priority>0.6</priority>
              </url>
            </urlset>
            """
        ),
        content_type="application/x-gzip",
    )

    assert result.kind == "urlset"
    assert result.warnings == []
    assert [entry.url for entry in result.urls] == ["https://example.com/thread/1"]
    assert result.urls[0].lastmod == datetime(2026, 5, 17, 10, 30, tzinfo=UTC)
    assert result.urls[0].priority_hint == 60


def test_parse_invalid_gzip_sitemap_returns_warning_instead_of_raising() -> None:
    result = parse_sitemap(
        "https://example.com/sitemap.xml.gz",
        b"not actually gzip",
        content_type="application/gzip",
    )

    assert result.kind == "invalid"
    assert result.urls == []
    assert result.sitemap_urls == []
    assert result.warnings[0].startswith("invalid gzip sitemap body:")


def test_parse_rss_sitemap_extracts_item_links() -> None:
    result = parse_sitemap(
        "https://example.com/feed.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0">
          <channel>
            <item>
              <link>https://example.com/thread/1</link>
              <pubDate>Sun, 17 May 2026 10:30:00 GMT</pubDate>
            </item>
            <item>
              <link>https://example.com/thread/2</link>
            </item>
          </channel>
        </rss>
        """,
    )

    assert result.kind == "rss"
    assert result.sitemap_urls == []
    assert [entry.url for entry in result.urls] == [
        "https://example.com/thread/1",
        "https://example.com/thread/2",
    ]
    assert result.urls[0].lastmod == datetime(2026, 5, 17, 10, 30, tzinfo=UTC)
    assert result.urls[0].priority_hint is None


def test_parse_rss_sitemap_warns_for_missing_item_link() -> None:
    result = parse_sitemap(
        "https://example.com/feed.xml",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0">
          <channel>
            <item><title>No link</title></item>
          </channel>
        </rss>
        """,
    )

    assert result.kind == "rss"
    assert result.urls == []
    assert result.warnings == ["ignored RSS sitemap item without link"]


def test_parse_atom_sitemap_extracts_entry_links() -> None:
    result = parse_sitemap(
        "https://example.com/feed.atom",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <link href="https://example.com/thread/1" />
            <updated>2026-05-17T10:30:00Z</updated>
          </entry>
          <entry>
            <link rel="alternate" href="https://example.com/thread/2" />
          </entry>
        </feed>
        """,
    )

    assert result.kind == "atom"
    assert result.sitemap_urls == []
    assert [entry.url for entry in result.urls] == [
        "https://example.com/thread/1",
        "https://example.com/thread/2",
    ]
    assert result.urls[0].lastmod == datetime(2026, 5, 17, 10, 30, tzinfo=UTC)
    assert result.urls[0].priority_hint is None


def test_parse_atom_sitemap_warns_for_missing_entry_link() -> None:
    result = parse_sitemap(
        "https://example.com/feed.atom",
        b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry><updated>2026-05-17T10:30:00Z</updated></entry>
        </feed>
        """,
    )

    assert result.kind == "atom"
    assert result.urls == []
    assert result.warnings == ["ignored Atom sitemap entry without link"]


def test_parse_robots_sitemaps_extracts_case_insensitive_absolute_refs() -> None:
    result = parse_robots_sitemaps(
        "https://example.com/robots.txt",
        b"""
        User-agent: *
        Disallow: /private
        Sitemap: https://example.com/sitemap.xml
        sitemap: https://cdn.example.net/sitemap-host.xml
        SITEMAP: http://example.com/legacy-sitemap.xml # legacy endpoint
        """,
    )

    assert result.kind == "robots"
    assert result.urls == []
    assert [entry.url for entry in result.sitemap_urls] == [
        "https://example.com/sitemap.xml",
        "https://cdn.example.net/sitemap-host.xml",
        "http://example.com/legacy-sitemap.xml",
    ]
    assert result.warnings == []


def test_parse_robots_sitemaps_strips_tabbed_inline_comment() -> None:
    result = parse_robots_sitemaps(
        "https://example.com/robots.txt",
        "Sitemap: https://example.com/sitemap.xml\t# primary sitemap\n",
    )

    assert [entry.url for entry in result.sitemap_urls] == ["https://example.com/sitemap.xml"]
    assert result.warnings == []


def test_parse_robots_sitemaps_warns_for_empty_relative_and_non_http_refs() -> None:
    result = parse_robots_sitemaps(
        "https://example.com/robots.txt",
        """
        Sitemap:
        Sitemap: /sitemap.xml
        Sitemap: ftp://example.com/sitemap.xml
        Sitemap: https://example.com/sitemap.xml
        Sitemap: https://example.com/sitemap.xml
        """,
    )

    assert [entry.url for entry in result.sitemap_urls] == ["https://example.com/sitemap.xml"]
    assert result.warnings == [
        "ignored empty robots Sitemap directive",
        "ignored non-absolute robots Sitemap URL: /sitemap.xml",
        "ignored non-absolute robots Sitemap URL: ftp://example.com/sitemap.xml",
    ]
