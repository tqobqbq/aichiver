from unittest.mock import MagicMock, patch

import pytest

from webarchiver.api.routes_search import search
from webarchiver.replay.capture_lookup import ReplayGraphError
from webarchiver.search.query import SearchFilters


def test_search_calls_service() -> None:
    db = MagicMock()
    expected = [{"capture_id": 1}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected) as mock_search:
        result = search("example", db=db)

    assert result == {
        "query": "example",
        "search_mode": "metadata_only",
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


def test_search_route_forwards_metadata_filters_topic_and_deduplicate() -> None:
    db = MagicMock()
    expected = [{"capture_id": 2}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected) as mock_search:
        result = search(
            "solar",
            capture_kind="get",
            url_contains="example.com",
            url_id=42,
            topic="portable-solar",
            deduplicate=True,
            db=db,
        )

    assert result == {
        "query": "solar",
        "search_mode": "metadata_only",
        "filters": {
            "capture_kind": "get",
            "url_contains": "example.com",
            "url_id": 42,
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
        ),
        topic="portable-solar",
        deduplicate=True,
    )


def test_search_route_can_include_archive_search_facets() -> None:
    db = MagicMock()
    items = [
        {"capture_id": 1, "capture_kind": "get", "http_status": 200, "matched_fields": ["final_url"]},
        {"capture_id": 2, "capture_kind": "post", "http_status": 404, "matched_fields": ["original_url"]},
    ]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=items) as mock_search:
        result = search("example", include_facets=True, db=db)

    assert result == {
        "query": "example",
        "search_mode": "metadata_only",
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
                {"value": "original_url", "count": 1},
            ],
            "search_source": [{"value": "metadata", "count": 2}],
        },
        "facets_metadata": {
            "source": "result_side_bounded_items",
            "item_count": 2,
            "aggregation_scope": "returned_items",
        },
    }
    mock_search.assert_called_once()


def test_search_route_plan_states_metadata_only_search() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=[]):
        result = search("thread", include_plan=True, db=db)

    assert result["search_mode"] == "metadata_only"
    assert result["search_plan"]["query"]["mode"] == "metadata_terms"
    assert "content_body_search_disabled" in result["search_plan"]["limitations"]


def test_search_route_reports_invalid_capture_graph() -> None:
    with patch(
        "webarchiver.api.routes_search.service.search_captures",
        side_effect=ReplayGraphError("dangling Artifact"),
    ), pytest.raises(Exception) as exc_info:
        search("example", db=MagicMock())

    assert getattr(exc_info.value, "status_code") == 503
    assert getattr(exc_info.value, "detail")["reason"] == "capture_graph_invalid"
