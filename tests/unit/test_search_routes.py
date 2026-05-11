from unittest.mock import MagicMock, patch

from webarchiver.api.routes_search import search


def test_search_route_exists() -> None:
    assert callable(search)


def test_search_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = [{"capture_id": 1}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected) as mock_search:
        result = search("example", db=db)

    assert result == {"query": "example", "items": expected}
    mock_search.assert_called_once_with(db, query_text="example")
