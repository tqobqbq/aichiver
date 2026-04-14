from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from webarchiver.db.models import ScriptRoute
from webarchiver.routes.repository import ScriptRouteRepository, normalize_apex_domain


def test_script_route_model_exists() -> None:
    table = ScriptRoute.__table__
    assert table.name == "script_routes"

    column_names = {column.name for column in table.columns}
    expected_columns = {
        "id",
        "apex_domain",
        "script_id",
        "status",
        "priority",
        "source",
        "reviewed_at",
        "review_note",
        "enabled_at",
        "disabled_at",
        "created_at",
        "notes_json",
    }
    assert expected_columns <= column_names
    assert "workspace_id" not in column_names
    assert "created_by" not in column_names
    assert "reviewed_by" not in column_names

    index_names = {index.name for index in table.indexes}
    expected_index_names = {
        "ix_script_routes_domain_status",
        "ix_script_routes_apex_domain",
        "ix_script_routes_script_id",
    }
    assert expected_index_names <= index_names
    assert "ix_script_routes_workspace_id" not in index_names
    assert "ix_script_routes_workspace_domain_status" not in index_names


def test_normalize_apex_domain_lowercases_and_strips() -> None:
    assert normalize_apex_domain(" Example.COM ") == "example.com"


def test_create_route_commits_and_refreshes() -> None:
    db = MagicMock()
    created_row = MagicMock()
    ScriptRoute_cls = MagicMock(return_value=created_row)

    with patch("webarchiver.routes.repository.ScriptRoute", ScriptRoute_cls):
        repo = ScriptRouteRepository(db)
        row = repo.create_route(
            apex_domain="TeSt.COM",
            script_id=9,
            source="manual",
        )

    assert row is created_row
    db.add.assert_called_once_with(created_row)
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(created_row)
    ScriptRoute_cls.assert_called_once()
    init_args = ScriptRoute_cls.call_args[1]
    assert init_args["apex_domain"] == "test.com"
    assert init_args["script_id"] == 9
    assert init_args["source"] == "manual"
    assert "workspace_id" not in init_args
    assert "created_by" not in init_args


def test_list_active_routes_queries_db() -> None:
    db = MagicMock()
    query = MagicMock()
    query.filter.return_value = query
    query.order_by.return_value = query
    query.all.return_value = [MagicMock()]
    db.query.return_value = query

    repo = ScriptRouteRepository(db)
    result = repo.list_active_routes()

    assert result == query.all.return_value
    db.query.assert_called_once_with(ScriptRoute)
    filter_args = query.filter.call_args[0]
    assert len(filter_args) == 1
    assert filter_args[0].compare(ScriptRoute.status == "active")
    assert query.order_by.call_count == 1
    order_args = query.order_by.call_args[0]
    assert order_args[0].compare(ScriptRoute.apex_domain.asc())
    assert order_args[1].compare(ScriptRoute.priority.desc())
    assert order_args[2].compare(ScriptRoute.id.asc())
    query.all.assert_called_once()


def test_activate_route_deactivates_prior_active_route() -> None:
    db = MagicMock()
    target_route = MagicMock()
    target_route.id = 5
    target_route.apex_domain = "example"

    route_query = MagicMock()
    route_query.filter.return_value.one.return_value = target_route
    update_query = MagicMock()
    update_inner = MagicMock()
    update_inner.update.return_value = 1
    update_query.filter.return_value = update_inner
    db.query.side_effect = [route_query, update_query]

    repo = ScriptRouteRepository(db)
    fixed_now = datetime(2025, 1, 2, tzinfo=UTC)

    with patch("webarchiver.routes.repository.datetime") as mock_datetime:
        mock_datetime.now.return_value = fixed_now
        result = repo.activate_route(route_id=target_route.id, review_note="looks good")

    assert result is target_route
    mock_datetime.now.assert_called_once_with(UTC)
    assert target_route.status == "active"
    assert target_route.reviewed_at == fixed_now
    assert target_route.review_note == "looks good"
    assert target_route.enabled_at == fixed_now
    update_filter_args = update_query.filter.call_args[0]
    assert len(update_filter_args) == 3
    assert update_filter_args[0].compare(ScriptRoute.apex_domain == target_route.apex_domain)
    assert update_filter_args[1].compare(ScriptRoute.status == "active")
    assert update_filter_args[2].compare(ScriptRoute.id != target_route.id)
    update_inner.update.assert_called_once_with(
        {"status": "disabled", "disabled_at": fixed_now},
        synchronize_session=False,
    )
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(target_route)
