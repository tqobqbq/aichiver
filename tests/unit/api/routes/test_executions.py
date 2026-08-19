from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from aichiver.api.routes import executions as routes_executions
from aichiver.application.archive import queries as archive_queries
from aichiver.capture_identity import pack_capture_id
from aichiver.replay.capture_lookup import ReplayGraphError, ReplaySelection
from aichiver.time import encode_project_second


def test_recent_executions_route_exists() -> None:
    assert callable(routes_executions.recent_executions)


def test_recent_capture_item_omits_unpersisted_completion_status() -> None:
    finished_at = datetime(2026, 8, 9, 12, tzinfo=UTC)
    capture_id = pack_capture_id(encode_project_second(finished_at), 0, 8)
    selection = ReplaySelection(
        kind="get",
        capture=SimpleNamespace(
            id=capture_id,
            final_url_override=None,
        ),
        url=SimpleNamespace(),
        artifact=SimpleNamespace(),
        original_url="https://example.com/root",
        capture_second=int(finished_at.timestamp()),
        response_content_type="text/html",
    )

    assert routes_executions._capture_item(selection) == {
        "kind": "get",
        "id": str(capture_id),
        "final_url": "https://example.com/root",
        "occurred_at": int(finished_at.timestamp()),
        "captured_at": int(finished_at.timestamp()),
    }


def test_execution_page_loads_one_verified_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    newer_id = pack_capture_id(101, 0, 1)
    older_id = pack_capture_id(100, 0, 1)
    query = MagicMock()
    query.options.return_value = query
    query.order_by.return_value = query
    query.limit.return_value = query
    query.all.return_value = [
        SimpleNamespace(id=newer_id),
        SimpleNamespace(id=older_id),
    ]
    db = MagicMock()
    db.query.return_value = query
    selections = [
        ReplaySelection(
            kind="get",
            capture=SimpleNamespace(id=capture_id),
            url=SimpleNamespace(),
            artifact=SimpleNamespace(),
            original_url="https://example.com/",
            capture_second=0,
            response_content_type="text/html",
        )
        for capture_id in (newer_id, older_id)
    ]
    loader = MagicMock(return_value=selections)
    monkeypatch.setattr(archive_queries, "capture_selections", loader)

    result = archive_queries.recent_execution_selections(
        db,
        capture_kind="get",
        max_id=None,
        limit=10,
    )

    assert result == selections
    loader.assert_called_once_with(
        db,
        capture_kind="get",
        capture_ids=[newer_id, older_id],
    )


def test_recent_executions_maps_corrupt_graph_to_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        archive_queries,
        "recent_execution_selections",
        MagicMock(side_effect=ReplayGraphError("dangling Artifact")),
    )

    with pytest.raises(HTTPException) as exc_info:
        routes_executions.recent_executions(cursor=None, limit=40, db=MagicMock())

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["reason"] == "capture_graph_invalid"
