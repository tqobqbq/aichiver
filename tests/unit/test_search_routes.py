from unittest.mock import MagicMock, patch

from webarchiver.api.routes_search import search
from webarchiver.search.query import SearchFilters


def test_search_route_exists() -> None:
    assert callable(search)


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
        ),
        topic="portable-solar",
        deduplicate=True,
    )
