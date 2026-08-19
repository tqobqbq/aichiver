from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from aichiver.api.routes import executions as routes_executions
from aichiver.application.archive import queries as archive_queries
from aichiver.capture_identity import pack_capture_id
from aichiver.replay.capture_lookup import ReplayGraphError, ReplaySelection
from aichiver.time import PROJECT_EPOCH_UTC


_CAPTURE_FINISHED_AT = PROJECT_EPOCH_UTC + timedelta(seconds=2_097_152)
_CAPTURE_ID = pack_capture_id(2_097_152, 0, 1)


def test_execution_trace_route_exists() -> None:
    assert callable(routes_executions.execution_trace)


def test_execution_trace_returns_verified_capture_without_frontier_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture = SimpleNamespace(
        id=_CAPTURE_ID,
        url_id=21,
        final_url_override=None,
        http_status=200,
    )
    selection = ReplaySelection(
        kind="get",
        capture=capture,
        url=SimpleNamespace(id=21),
        artifact=SimpleNamespace(),
        original_url="https://example.com/root",
        capture_second=int(_CAPTURE_FINISHED_AT.timestamp()),
        response_content_type="text/html",
    )
    loader = MagicMock(return_value=selection)
    monkeypatch.setattr(archive_queries, "execution_selection", loader)
    db = MagicMock()

    result = routes_executions.execution_trace("get", str(_CAPTURE_ID), db=db)

    assert result == {
        "capture": {
            "id": str(_CAPTURE_ID),
            "kind": "get",
            "final_url": "https://example.com/root",
            "http_status": 200,
        },
        "frontier_children": [],
    }
    loader.assert_called_once_with(
        db,
        capture_kind="get",
        capture_id=_CAPTURE_ID,
    )


def test_execution_trace_maps_invalid_slot_to_400() -> None:
    foreign_slot_id = pack_capture_id(2_097_152, 1, 1)

    with pytest.raises(HTTPException) as exc_info:
        routes_executions.execution_trace(
            "get",
            str(foreign_slot_id),
            db=MagicMock(),
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["reason"] == "invalid_capture_id"


def test_execution_trace_maps_corrupt_graph_to_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        archive_queries,
        "execution_selection",
        MagicMock(side_effect=ReplayGraphError("path digest mismatch")),
    )

    with pytest.raises(HTTPException) as exc_info:
        routes_executions.execution_trace("get", str(_CAPTURE_ID), db=MagicMock())

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["reason"] == "capture_graph_invalid"
