import json

from types import SimpleNamespace

from unittest.mock import MagicMock

import pytest

from fastapi import HTTPException

from sqlalchemy.orm import Session

from aichiver.api.routes.tables.routes import list_table_rows, list_tables

from aichiver.api.routes.tables.serialization import (
    serialize_model as _serialize_model,
)

from aichiver.application.platform import table_browser

from aichiver.capture_identity import pack_capture_id

from aichiver.db.enums import HumanSubjectKind

from aichiver.db.models import GetCapture, PostCapture

from aichiver.replay.capture_lookup import ReplayGraphError


def test_table_routes_exist() -> None:
    assert callable(list_tables)
    assert callable(list_table_rows)


def test_table_rows_serialize_capture_identities_losslessly_and_with_state_kind() -> (
    None
):
    capture_id = pack_capture_id(2_097_152, 0, 1)
    columns = {"id": object()}

    capture = _serialize_model(
        SimpleNamespace(id=capture_id),
        columns,
        table_name="get_captures",
    )
    state = _serialize_model(
        SimpleNamespace(last_complete_get_capture_id=capture_id),
        {"last_complete_get_capture_id": object()},
        table_name="get_url_states",
    )
    capture_label = _serialize_model(
        SimpleNamespace(
            subject_kind=HumanSubjectKind.GET_CAPTURE,
            subject_id=capture_id,
        ),
        {"subject_id": object()},
        table_name="human_labels",
    )
    url_label = _serialize_model(
        SimpleNamespace(subject_kind=HumanSubjectKind.GET_URL, subject_id=7),
        {"subject_id": object()},
        table_name="human_labels",
    )

    encoded = json.loads(
        json.dumps(
            {
                "capture": capture,
                "state": state,
                "capture_label": capture_label,
                "url_label": url_label,
            }
        )
    )
    assert encoded == {
        "capture": {"id": {"kind": "get", "id": "9007199254740993"}},
        "state": {
            "last_complete_get_capture_id": {
                "kind": "get",
                "id": "9007199254740993",
            }
        },
        "capture_label": {"subject_id": {"kind": "get", "id": "9007199254740993"}},
        "url_label": {"subject_id": 7},
    }


@pytest.mark.parametrize(
    ("table_name", "capture_kind", "model"),
    [
        ("get_captures", "get", GetCapture),
        ("post_captures", "post", PostCapture),
    ],
)
def test_capture_table_page_batch_verifies_rows_including_lookahead(
    table_name: str,
    capture_kind: str,
    model: type,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    newer_id = pack_capture_id(2_097_152, 0, 2)
    older_id = pack_capture_id(2_097_152, 0, 1)
    rows = [
        _capture_table_row(model, newer_id),
        _capture_table_row(model, older_id),
    ]
    db, query = _capture_table_query(rows)
    calls: list[tuple[object, str, list[int]]] = []

    def verify(
        selected_db: object,
        *,
        capture_kind: str,
        capture_ids: list[int],
    ) -> list[SimpleNamespace]:
        calls.append((selected_db, capture_kind, list(capture_ids)))
        by_id = {int(row.id): row for row in rows}
        return [
            SimpleNamespace(kind=capture_kind, capture=by_id[capture_id])
            for capture_id in capture_ids
        ]

    monkeypatch.setattr(table_browser, "capture_selections", verify)

    result = list_table_rows(
        table_name,
        limit=1,
        cursor=None,
        sort_by="id",
        sort_dir="desc",
        filter_column=None,
        filter_op="contains",
        filter_value=None,
        db=db,
    )

    assert calls == [(db, capture_kind, [newer_id, older_id])]
    assert [item["id"] for item in result["items"]] == [
        {"kind": capture_kind, "id": str(newer_id)}
    ]
    assert result["has_more"] is True
    assert isinstance(result["next_cursor"], str)
    db.query.assert_called_once_with(model)
    query.order_by.return_value.limit.assert_called_once_with(2)


def test_capture_table_page_fails_closed_when_graph_verification_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)
    db, _query = _capture_table_query([_capture_table_row(GetCapture, capture_id)])

    def reject(*_args: object, **_kwargs: object) -> list[object]:
        raise ReplayGraphError("dangling Capture graph")

    monkeypatch.setattr(table_browser, "capture_selections", reject)

    with pytest.raises(HTTPException) as exc_info:
        list_table_rows(
            "get_captures",
            limit=1,
            cursor=None,
            sort_by="id",
            sort_dir="desc",
            filter_column=None,
            filter_op="contains",
            filter_value=None,
            db=db,
        )

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == {
        "status": "error",
        "error_kind": "storage_error",
        "reason": "capture_graph_invalid",
        "next_action": "inspect_logs",
    }


def _capture_table_row(model: type, capture_id: int) -> GetCapture | PostCapture:
    common = {
        "id": capture_id,
        "url_id": 3,
        "content_type_code": 5,
        "proxy_endpoint_id": None,
        "http_status": 200,
        "final_url_override": None,
    }
    if model is GetCapture:
        return GetCapture(artifact_id=7, **common)
    if model is PostCapture:
        return PostCapture(
            request_artifact_id=7,
            response_artifact_id=8,
            **common,
        )
    raise TypeError("unsupported Capture model")


def _capture_table_query(
    rows: list[GetCapture | PostCapture],
) -> tuple[MagicMock, MagicMock]:
    db = MagicMock(spec=Session)
    query = MagicMock()
    db.query.return_value = query
    query.order_by.return_value.limit.return_value.all.return_value = rows
    return db, query
