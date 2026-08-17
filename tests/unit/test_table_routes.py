import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.api import routes_tables
from webarchiver.api.app import create_app
from webarchiver.api.keyset import datetime_cursor_value, encode_cursor
from webarchiver.api.routes_tables import _serialize_model, list_table_rows, list_tables
from webarchiver.capture_identity import pack_capture_id
from webarchiver.db.enums import HumanSubjectKind
from webarchiver.db.models import (
    ApexRateLimitWindow,
    GetCapture,
    PostCapture,
    RuntimeSetting,
)
from webarchiver.replay.capture_lookup import ReplayGraphError


def test_table_routes_exist() -> None:
    assert callable(list_tables)
    assert callable(list_table_rows)


def test_table_rows_serialize_only_capture_identity_columns_as_decimal_strings() -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)
    columns = {"id": object()}

    capture = _serialize_model(
        SimpleNamespace(id=capture_id),
        columns,
        table_name="get_captures",
    )
    state = _serialize_model(
        SimpleNamespace(last_capture_id=capture_id),
        {"last_capture_id": object()},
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
        "capture": {"id": "9007199254740993"},
        "state": {"last_capture_id": "9007199254740993"},
        "capture_label": {"subject_id": "9007199254740993"},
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

    monkeypatch.setattr(routes_tables, "capture_selections", verify)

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
    assert [item["id"] for item in result["items"]] == [str(newer_id)]
    assert result["has_more"] is True
    assert isinstance(result["next_cursor"], str)
    db.query.assert_called_once_with(model)
    query.order_by.return_value.limit.assert_called_once_with(2)


def test_capture_table_page_fails_closed_when_graph_verification_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)
    db, _query = _capture_table_query(
        [_capture_table_row(GetCapture, capture_id)]
    )

    def reject(*_args: object, **_kwargs: object) -> list[object]:
        raise ReplayGraphError("dangling Capture graph")

    monkeypatch.setattr(routes_tables, "capture_selections", reject)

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


def test_list_tables_exposes_allowlisted_operational_tables(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        result = list_tables(db)

    table_names = {row["name"] for row in result["items"]}
    assert {"get_urls", "get_captures", "post_captures"}.issubset(table_names)
    assert "proxies" not in table_names
    assert "search_documents" not in table_names


@pytest.mark.parametrize(
    ("sort_dir", "expected_keys"),
    [("asc", ["earlier", "later"]), ("desc", ["later", "earlier"])],
)
def test_project_second_cursor_uses_string_primary_key_without_losing_ties(
    sort_dir: str,
    expected_keys: list[str],
    postgres_database_engine: Engine,
) -> None:
    maker = sessionmaker(bind=postgres_database_engine, expire_on_commit=False)
    with maker() as db:
        second = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
        db.add_all(
            [
                RuntimeSetting(
                    key="earlier",
                    value_json={"value": 1},
                    created_at=second.replace(microsecond=100_000),
                ),
                RuntimeSetting(
                    key="later",
                    value_json={"value": 2},
                    created_at=second.replace(microsecond=900_000),
                ),
            ]
        )
        db.commit()

        from webarchiver.api.deps import db_session

        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        client = TestClient(app)
        pages = _all_pages(
            client,
            "runtime_settings",
            sort_by="created_at",
            sort_dir=sort_dir,
        )

        assert [page["items"][0]["key"] for page in pages] == expected_keys
        assert [page["items"][0]["created_at"] for page in pages] == [int(second.timestamp())] * 2
        assert pages[0]["has_more"] is True
        assert pages[1]["has_more"] is False
        assert pages[1]["next_cursor"] is None


@pytest.mark.parametrize("sort_dir", ["asc", "desc"])
def test_project_second_cursor_uses_the_complete_composite_primary_key(
    sort_dir: str,
    postgres_database_engine: Engine,
) -> None:
    maker = sessionmaker(bind=postgres_database_engine, expire_on_commit=False)
    with maker() as db:
        second = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
        identities = [("a.example", 1), ("a.example", 2), ("b.example", 1)]
        db.add_all(
            ApexRateLimitWindow(
                apex_hostname=hostname,
                duration_ns=duration,
                window_started_at=second,
                window_ends_at=second + timedelta(seconds=2),
                used_cost=0,
            )
            for hostname, duration in reversed(identities)
        )
        db.commit()

        from webarchiver.api.deps import db_session

        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        pages = _all_pages(
            TestClient(app),
            "apex_rate_limit_windows",
            sort_by="window_started_at",
            sort_dir=sort_dir,
        )

        observed = [
            (page["items"][0]["apex_hostname"], page["items"][0]["duration_ns"])
            for page in pages
        ]
        assert observed == (identities if sort_dir == "asc" else identities[::-1])
        assert len(set(observed)) == len(identities)


def test_table_cursor_rejects_a_malformed_primary_key_shape(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        second = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
        db.add(
            RuntimeSetting(
                key="stable-key",
                value_json={},
                created_at=second,
            )
        )
        db.commit()

        from webarchiver.api.deps import db_session

        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        malformed = encode_cursor(
            "table:runtime_settings",
            {
                "value": datetime_cursor_value(second),
                "primary_key": [{"name": "id", "value": 1}],
            },
            filters={
                "sort_by": "created_at",
                "sort_dir": "asc",
                "filter_column": None,
                "filter_op": "contains",
                "filter_value": None,
            },
        )
        response = TestClient(app).get(
            "/api/tables/runtime_settings",
            params={
                "sort_by": "created_at",
                "sort_dir": "asc",
                "cursor": malformed,
            },
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "invalid cursor"


def test_table_cursor_rejects_a_sort_value_that_disagrees_with_its_primary_key(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        db.add(RuntimeSetting(key="actual-key", value_json={}))
        db.commit()

        from webarchiver.api.deps import db_session

        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        malformed = encode_cursor(
            "table:runtime_settings",
            {
                "value": "different-key",
                "primary_key": [{"name": "key", "value": "actual-key"}],
            },
            filters={
                "sort_by": "key",
                "sort_dir": "asc",
                "filter_column": None,
                "filter_op": "contains",
                "filter_value": None,
            },
        )
        response = TestClient(app).get(
            "/api/tables/runtime_settings",
            params={"sort_by": "key", "sort_dir": "asc", "cursor": malformed},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "invalid cursor"


def test_table_without_id_defaults_to_its_first_primary_key(
    postgres_database_engine: Engine,
) -> None:
    with Session(postgres_database_engine) as db:
        db.add(RuntimeSetting(key="setting-key", value_json={}))
        db.commit()

        from webarchiver.api.deps import db_session

        app = create_app()
        app.dependency_overrides[db_session] = lambda: db
        response = TestClient(app).get("/api/tables/runtime_settings")

        assert response.status_code == 200
        assert response.json()["ordering"] == {"sort_by": "key", "sort_dir": "desc"}


def _all_pages(
    client: TestClient,
    table_name: str,
    *,
    sort_by: str,
    sort_dir: str,
) -> list[dict[str, object]]:
    pages: list[dict[str, object]] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        params = {"sort_by": sort_by, "sort_dir": sort_dir, "limit": 1}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get(f"/api/tables/{table_name}", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        pages.append(page)
        cursor = page["next_cursor"]
        if cursor is None:
            return pages
        assert cursor not in seen_cursors
        seen_cursors.add(cursor)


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
