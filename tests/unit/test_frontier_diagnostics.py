from unittest.mock import MagicMock, patch

from webarchiver.api.routes_frontier import diagnose_frontier, list_frontier, run_next_frontier


def test_frontier_routes_exist() -> None:
    assert callable(list_frontier)
    assert callable(diagnose_frontier)
    assert callable(run_next_frontier)


def test_list_frontier_returns_items_without_workspace_id() -> None:
    item = type(
        "FrontierRow",
        (),
        {
            "id": 1,
            "url_id": 3,
            "status": type("Status", (), {"value": "queued"})(),
            "depth": 2,
            "suggested_priority": 50,
            "reason": "seed",
            "should_render": False,
            "next_eligible_at": None,
            "attempt_count": 0,
        },
    )()
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [item]

    result = list_frontier(db=db)

    assert result == {
        "items": [
            {
                "id": 1,
                "url_id": 3,
                "status": "queued",
                "depth": 2,
                "suggested_priority": 50,
                "reason": "seed",
                "should_render": False,
                "next_eligible_at": None,
                "attempt_count": 0,
            }
        ]
    }


def test_diagnose_frontier_returns_payload_without_workspace_id() -> None:
    item = type(
        "FrontierRow",
        (),
        {
            "id": 4,
            "status": type("Status", (), {"value": "queued"})(),
            "next_eligible_at": None,
            "suggested_priority": 90,
            "reason": "discovered",
            "should_render": True,
            "attempt_count": 1,
            "source_capture_kind": None,
            "source_capture_id": None,
        },
    )()
    url_row = type("UrlRow", (), {"original_url": "https://example.com/page"})()
    full_domain = type("FullDomainRow", (), {"id": 6, "subdomain": "www"})()
    apex_domain = type(
        "ApexDomainRow",
        (),
        {
            "apex_hostname": "example.com",
            "success_count": 2,
            "failure_count": 1,
            "crawl_count": 3,
            "cooldown_until": None,
        },
    )()
    joined_query = MagicMock()
    joined_query.join.return_value.join.return_value.join.return_value.filter.return_value.one_or_none.return_value = (
        item,
        url_row,
        full_domain,
        apex_domain,
    )
    db = MagicMock()
    db.query.return_value = joined_query

    with patch("webarchiver.api.routes_frontier.current_budget_score", return_value=77):
        result = diagnose_frontier(4, db=db)

    assert result["frontier_id"] == 4
    assert result["url"] == "https://example.com/page"
    assert result["budget_score"] == 77
    assert result["domain"]["apex_hostname"] == "example.com"
    assert result["source_capture"]["script_id"] is None


def test_run_next_frontier_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier(db=db)

    assert result == expected
    mock_run.assert_called_once_with(db)
