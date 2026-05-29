from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_search import search
from webarchiver.search.query import SearchFilters




def test_search_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = [{"capture_id": 1}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected) as mock_search:
        result = search("example", db=db)

    assert result == {
        "query": "example",
        "filters": {},
        "topic": None,
        "deduplicate": False,
        "items": expected,
    }
    mock_search.assert_called_once_with(
        db,
        query_text="example",
        filters=SearchFilters(),
        topic=None,
        deduplicate=False,
    )


def test_search_route_forwards_v2_filters_topic_and_deduplicate() -> None:
    db = MagicMock()
    expected = [{"capture_id": 2}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected) as mock_search:
        result = search(
            "solar",
            capture_kind="get",
            url_contains="example.com",
            url_id=42,
            script_version="example@v2",
            language="en-US",
            readability_status="probably_readable",
            max_template_noise_ratio=0.25,
            min_readability_score=100,
            topic="portable-solar",
            deduplicate=True,
            db=db,
        )

    assert result == {
        "query": "solar",
        "filters": {
            "capture_kind": "get",
            "url_contains": "example.com",
            "url_id": 42,
            "script_version": "example@v2",
            "language": "en-US",
            "readability_status": "probably_readable",
            "max_template_noise_ratio": 0.25,
            "min_readability_score": 100,
        },
        "topic": "portable-solar",
        "deduplicate": True,
        "items": expected,
    }
    mock_search.assert_called_once_with(
        db,
        query_text="solar",
        filters=SearchFilters(
            capture_kind="get",
            url_contains="example.com",
            url_id=42,
            script_version="example@v2",
            language="en-US",
            readability_status="probably_readable",
            max_template_noise_ratio=0.25,
            min_readability_score=100,
        ),
        topic="portable-solar",
        deduplicate=True,
    )


def test_search_route_can_include_archive_search_facets() -> None:
    db = MagicMock()
    items = [
        {"capture_id": 1, "capture_kind": "get", "http_status": 200, "matched_fields": ["final_url"], "language": "en-US"},
        {"capture_id": 2, "capture_kind": "post", "http_status": 404, "matched_fields": ["readable_text"], "language": "zh-Hans"},
    ]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=items) as mock_search:
        result = search("example", include_facets=True, db=db)

    assert result == {
        "query": "example",
        "filters": {},
        "topic": None,
        "deduplicate": False,
        "items": items,
        "facets": {
            "capture_kind": [
                {"value": "get", "count": 1},
                {"value": "post", "count": 1},
            ],
            "http_status": [
                {"value": "200", "count": 1},
                {"value": "404", "count": 1},
            ],
            "matched_fields": [
                {"value": "final_url", "count": 1},
                {"value": "readable_text", "count": 1},
            ],
            "search_source": [{"value": "fallback", "count": 2}],
            "language": [
                {"value": "en-US", "count": 1},
                {"value": "zh-Hans", "count": 1},
            ],
            "readability_status": [{"value": "unknown", "count": 2}],
        },
        "facets_metadata": {
            "source": "result_side_bounded_items",
            "item_count": 2,
            "aggregation_scope": "returned_items",
        },
    }
    mock_search.assert_called_once()


def test_search_route_can_include_query_filter_plan() -> None:
    db = MagicMock()
    expected = [{"capture_id": 3}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected):
        result = search(
            "solar kit",
            capture_kind="get",
            language="en-US",
            readability_status="probably_readable",
            include_plan=True,
            topic="portable-solar",
            db=db,
        )

    assert result["items"] == expected
    assert result["search_plan"] == {
        "profile": "webarchiver-search-query-filter-plan-v1",
        "query": {
            "text": "solar kit",
            "mode": "full_text_terms",
        },
        "filters": {
            "source": "SearchFilters",
            "active": {
                "capture_kind": "get",
                "language": "en-US",
                "readability_status": "probably_readable",
            },
            "filters_affect_rank": False,
        },
        "ranking": {
            "source": "field_weights_plus_topic_bonus",
            "topic": "portable-solar",
        },
    }
























































































