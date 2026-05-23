import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from webarchiver.api.app import create_app
from webarchiver.api.routes_replay import (
    _fallback_timemap_records_for_url,
    _indexed_timemap_records_for_url,
    _response_capture_for_url,
    render_replay_capture,
    replay_readiness_profile,
    replay_resource,
    replay_temporal_coverage_profile,
    replay_urlkey_index_coverage,
)
from webarchiver.db.models import ReplayUrlkeyCaptureIndex, GetCapture, PendingNetworkResponse, PostCapture
from webarchiver.replay.memento import (
    cdxj_lookup_key_evidence,
    memento_timemap_entry_for_capture,
    replay_urlkey_index_plan,
)
from webarchiver.shared_storage import encode_pending_response_body


class _FakeReplayQuery:
    def __init__(self, row: object | None) -> None:
        self._row = row

    def filter(self, *args: object) -> "_FakeReplayQuery":
        return self

    def order_by(self, *args: object) -> "_FakeReplayQuery":
        return self

    def limit(self, value: int) -> "_FakeReplayQuery":
        return self

    def one_or_none(self) -> object | None:
        return self._row


class _FakeReplayDb:
    def __init__(self, rows_by_model: dict[type, object | None]) -> None:
        self._rows_by_model = rows_by_model

    def query(self, model: type) -> _FakeReplayQuery:
        return _FakeReplayQuery(self._rows_by_model.get(model))


def _fallback_records(captures: list[tuple[str, object]]) -> list[tuple[dict[str, object], object]]:
    records: list[tuple[dict[str, object], object]] = []
    for capture_kind, capture in captures:
        entry = memento_timemap_entry_for_capture(capture, capture_kind=capture_kind)
        if entry is not None:
            records.append((entry, capture))
    return records


def _create_replay_capture_sqlite_tables(connection: object) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE get_captures (
                id INTEGER PRIMARY KEY,
                url_id INTEGER NOT NULL,
                script_id INTEGER NOT NULL,
                artifact_id INTEGER,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                content_type_code INTEGER,
                response_headers_json TEXT,
                final_url TEXT,
                session_credential_id INTEGER,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE post_captures (
                id INTEGER PRIMARY KEY,
                url_id INTEGER NOT NULL,
                script_id INTEGER NOT NULL,
                request_artifact_id INTEGER,
                response_artifact_id INTEGER,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                content_type_code INTEGER,
                response_headers_json TEXT,
                final_url TEXT,
                session_credential_id INTEGER,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )


def test_replay_routes_exist() -> None:
    assert callable(render_replay_capture)
    assert callable(replay_resource)
    assert callable(replay_readiness_profile)
    assert callable(replay_temporal_coverage_profile)
    assert callable(replay_urlkey_index_coverage)


def test_replay_urlkey_index_coverage_profile_route_delegates_limit() -> None:
    db = MagicMock()
    expected = {"profile": "outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1"}

    with patch(
        "webarchiver.api.routes_replay.replay_urlkey_index_coverage_profile",
        return_value=expected,
    ) as mock_profile:
        result = replay_urlkey_index_coverage(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_replay_timemap_lists_mementos_for_original_url() -> None:
    client = TestClient(create_app())
    capture = type(
        "Capture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", capture)]),
    ):
        response = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage")

    assert response.status_code == 200
    assert response.json() == {
        "original_url": "https://example.com/page",
        "timemap_format": "application/json",
        "timegate_url": "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage",
        "timemap_urls": {
            "json": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
            "link": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link",
            "cdxj": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=cdxj",
            "ndjson": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson",
        },
        "count": 1,
        "page": {
            "limit": 1000,
            "returned_count": 1,
            "has_more": False,
            "next_cursor": None,
            "index_source": "capture_table_scan_fallback",
            "cursor": None,
            "raw_url_persisted": False,
            "payload_bytes_returned": False,
            "limitations": [
                "bounded_timemap_page",
                "cursor_uses_urlkey_timestamp_capture_id",
                "not_full_timemap_when_has_more",
                "not_global_cdx_server",
                "not_access_control_decision",
                "raw_url_not_returned",
                "payload_bytes_not_returned",
            ],
        },
        "mementos": [
            {
                "capture_kind": "get",
                "capture_id": 7,
                "datetime": "Mon, 11 May 2026 09:30:00 GMT",
                "memento_url": "/api/replay/get/7/render",
            }
        ],
    }


def test_replay_timemap_paginates_persisted_urlkey_index_without_capture_scan() -> None:
    client = TestClient(create_app())
    indexed_entries = [
        SimpleNamespace(
            timemap_entry={
                "capture_kind": "get",
                "capture_id": 7,
                "datetime": "Mon, 11 May 2026 09:00:00 GMT",
                "memento_url": "/api/replay/get/7/render",
            },
            index_row=ReplayUrlkeyCaptureIndex(
                urlkey_hash_prefix="unused",
                urlkey="com,example)/page",
                timestamp="20260511090000",
                capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                capture_kind="get",
                capture_id=7,
            ),
        ),
        SimpleNamespace(
            timemap_entry={
                "capture_kind": "post",
                "capture_id": 8,
                "datetime": "Mon, 11 May 2026 10:00:00 GMT",
                "memento_url": "/api/replay/post/8/render",
            },
            index_row=ReplayUrlkeyCaptureIndex(
                urlkey_hash_prefix="unused",
                urlkey="com,example)/page",
                timestamp="20260511100000",
                capture_datetime=datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
                capture_kind="post",
                capture_id=8,
            ),
        ),
    ]

    with (
        patch(
            "webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries",
            return_value=indexed_entries,
        ) as mock_index,
        patch("webarchiver.api.routes_replay._fallback_timemap_records_for_url", return_value=[]) as mock_capture_scan,
    ):
        response = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&limit=1")

    assert response.status_code == 200
    payload = response.json()
    assert payload["mementos"] == [
        {
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 09:00:00 GMT",
            "memento_url": "/api/replay/get/7/render",
        }
    ]
    assert payload["page"] == {
        "limit": 1,
        "returned_count": 1,
        "has_more": True,
        "next_cursor": "20260511090000:get:7",
        "index_source": "replay_urlkey_capture_index",
        "cursor": None,
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "limitations": [
            "bounded_timemap_page",
            "cursor_uses_urlkey_timestamp_capture_id",
            "not_full_timemap_when_has_more",
            "not_global_cdx_server",
            "not_access_control_decision",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    assert mock_index.call_count == 1
    args, kwargs = mock_index.call_args
    assert args[1] == "https://example.com/page"
    assert kwargs == {"limit": 2, "after": None}
    mock_capture_scan.assert_not_called()


def test_replay_timemap_fallback_applies_cursor_and_limit() -> None:
    client = TestClient(create_app())
    captures = [
        (
            "get",
            type(
                "GetCapture",
                (),
                {
                    "id": 7,
                    "final_url": "https://example.com/page",
                    "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    "started_at": None,
                },
            )(),
        ),
        (
            "post",
            type(
                "PostCapture",
                (),
                {
                    "id": 8,
                    "final_url": "https://example.com/page",
                    "finished_at": datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
                    "started_at": None,
                },
            )(),
        ),
        (
            "get",
            type(
                "GetCapture",
                (),
                {
                    "id": 9,
                    "final_url": "https://example.com/page",
                    "finished_at": datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
                    "started_at": None,
                },
            )(),
        ),
    ]

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records(captures[1:]),
    ) as mock_fallback:
        response = client.get(
            "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&limit=1&cursor=20260511090000:get:7"
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["mementos"] == [
        {
            "capture_kind": "post",
            "capture_id": 8,
            "datetime": "Mon, 11 May 2026 10:00:00 GMT",
            "memento_url": "/api/replay/post/8/render",
        }
    ]
    assert payload["page"]["index_source"] == "capture_table_scan_fallback"
    assert payload["page"]["has_more"] is True
    assert payload["page"]["next_cursor"] == "20260511100000:post:8"
    assert payload["page"]["cursor"] == "20260511090000:get:7"
    args, kwargs = mock_fallback.call_args
    assert args[1] == "https://example.com/page"
    assert kwargs == {"limit": 2, "after": ("20260511090000", "get", 7)}


def test_replay_timemap_empty_indexed_page_after_cursor_does_not_fall_back() -> None:
    client = TestClient(create_app())
    prior_indexed_entry = SimpleNamespace(
        timemap_entry={
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 09:00:00 GMT",
            "memento_url": "/api/replay/get/7/render",
        },
        index_row=ReplayUrlkeyCaptureIndex(
            urlkey_hash_prefix="unused",
            urlkey="com,example)/page",
            timestamp="20260511090000",
            capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            capture_kind="get",
            capture_id=7,
        ),
    )

    with (
        patch(
            "webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries",
            side_effect=[[], [prior_indexed_entry]],
        ) as mock_index,
        patch("webarchiver.api.routes_replay._fallback_timemap_records_for_url", return_value=[]) as mock_fallback,
    ):
        response = client.get(
            "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&limit=1&cursor=20260511090000%3Aget%3A7"
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 0
    assert payload["mementos"] == []
    assert payload["page"]["index_source"] == "replay_urlkey_capture_index"
    assert payload["page"]["has_more"] is False
    assert payload["page"]["next_cursor"] is None
    assert payload["page"]["cursor"] == "20260511090000:get:7"
    assert mock_index.call_count == 2
    assert mock_index.call_args_list[0].kwargs == {"limit": 2, "after": ("20260511090000", "get", 7)}
    assert mock_index.call_args_list[1].kwargs == {"limit": 1, "after": None}
    mock_fallback.assert_not_called()


def test_replay_timemap_rejects_invalid_limit_and_cursor() -> None:
    client = TestClient(create_app())

    bad_limit = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&limit=0")
    bad_cursor = client.get(
        "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&cursor=not-a-cursor"
    )

    assert bad_limit.status_code == 400
    assert bad_limit.json() == {"detail": "limit must be between 1 and 5000"}
    assert bad_cursor.status_code == 400
    assert bad_cursor.json() == {"detail": "invalid timemap cursor"}


def test_indexed_timemap_records_rolls_back_failed_persisted_index_lookup() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries",
        side_effect=SQLAlchemyError("missing replay index"),
    ):
        assert _indexed_timemap_records_for_url(db, "https://example.com/page") == []

    db.rollback.assert_called_once_with()


def test_replay_timemap_sorts_mementos_by_capture_datetime() -> None:
    client = TestClient(create_app())
    older_post = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()
    newer_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", newer_get), ("post", older_post)]),
    ):
        response = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage")

    assert response.status_code == 200
    assert [item["datetime"] for item in response.json()["mementos"]] == [
        "Mon, 11 May 2026 09:00:00 GMT",
        "Mon, 11 May 2026 10:00:00 GMT",
    ]


def test_fallback_timemap_records_apply_cursor_before_limit_across_capture_tables() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_replay_capture_sqlite_tables(connection)
    factory = sessionmaker(bind=engine, future=True)
    with factory() as db:
        db.add_all(
            [
                GetCapture(
                    id=1,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 8, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                GetCapture(
                    id=7,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                GetCapture(
                    id=9,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                GetCapture(
                    id=10,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/other",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
                PostCapture(
                    id=8,
                    url_id=1,
                    script_id=1,
                    final_url="https://example.com/page",
                    finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    is_deleted=False,
                ),
            ]
        )
        db.commit()

        records = _fallback_timemap_records_for_url(
            db,
            "https://example.com/page",
            limit=2,
            after=("20260511090000", "get", 7),
        )

    assert [(entry["capture_kind"], entry["capture_id"]) for entry, _capture in records] == [
        ("get", 9),
        ("post", 8),
    ]


def test_replay_temporal_coverage_profile_summarizes_memento_gaps_without_raw_url() -> None:
    client = TestClient(create_app())
    older = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page?token=secret",
            "finished_at": datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()
    middle = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://example.com/page?token=secret",
            "finished_at": datetime(2026, 1, 3, 0, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()
    newer = type(
        "GetCapture",
        (),
        {
            "id": 9,
            "final_url": "https://example.com/page?token=secret",
            "finished_at": datetime(2026, 2, 20, 0, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._memento_captures_for_url",
        return_value=[("get", newer), ("get", older), ("post", middle)],
    ):
        response = client.get(
            "/api/replay/temporal-coverage-profile"
            "?url=https%3A%2F%2Fexample.com%2Fpage%3Ftoken%3Dsecret"
            "&stale_gap_days=30"
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "profile": "memento-pywb-inspired-replay-temporal-coverage-profile-v1",
        "source": "replay_memento_capture_lookup",
        "index_source": "capture_table_scan",
        "lookup_scope": "urlkey_timestamp_coverage",
        "urlkey": "com,example)/page",
        "urlkey_hash_prefix": hashlib.sha256("com,example)/page?token=secret".encode("utf-8")).hexdigest()[:16],
        "capture_count": 3,
        "dated_capture_count": 3,
        "capture_kind_counts": {"get": 2, "post": 1},
        "datetime_range": {
            "first": "Thu, 01 Jan 2026 00:00:00 GMT",
            "latest": "Fri, 20 Feb 2026 00:00:00 GMT",
        },
        "gap_summary": {
            "gap_count": 2,
            "max_gap_seconds": 4_147_200,
            "average_gap_seconds": 2_160_000,
            "stale_gap_threshold_seconds": 2_592_000,
            "stale_gap_count": 1,
            "gap_bucket_counts": {"1_7_days": 1, "over_threshold": 1},
        },
        "coverage_status": "stale_gaps_present",
        "interval_profiles": [
            {
                "from_capture_kind": "get",
                "from_capture_id": 7,
                "from_datetime": "Thu, 01 Jan 2026 00:00:00 GMT",
                "to_capture_kind": "post",
                "to_capture_id": 8,
                "to_datetime": "Sat, 03 Jan 2026 00:00:00 GMT",
                "gap_seconds": 172_800,
                "gap_days": 2.0,
            },
            {
                "from_capture_kind": "post",
                "from_capture_id": 8,
                "from_datetime": "Sat, 03 Jan 2026 00:00:00 GMT",
                "to_capture_kind": "get",
                "to_capture_id": 9,
                "to_datetime": "Fri, 20 Feb 2026 00:00:00 GMT",
                "gap_seconds": 4_147_200,
                "gap_days": 48.0,
            },
        ],
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "limitations": [
            "compact_profile_only",
            "bounded_current_lookup_only",
            "capture_table_scan_fallback",
            "not_global_cdx_server",
            "not_revisit_schedule",
            "not_warc_record_locator",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    dumped = json.dumps(payload)
    assert "https://example.com" not in dumped
    assert "token=secret" not in dumped


def test_replay_temporal_coverage_profile_rejects_invalid_gap_threshold() -> None:
    client = TestClient(create_app())

    response = client.get("/api/replay/temporal-coverage-profile?url=https%3A%2F%2Fexample.com&stale_gap_days=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "stale_gap_days must be between 1 and 3650"}


def test_replay_timemap_can_return_link_format() -> None:
    client = TestClient(create_app())
    older_post = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()
    newer_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", newer_get), ("post", older_post)]),
    ):
        response = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/link-format")
    assert response.text.splitlines() == [
        '<https://example.com/page>; rel="original"',
        '</api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timegate"',
        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link>; rel="self"; type="application/link-format"',
        '</api/replay/post/8/render>; rel="memento"; datetime="Mon, 11 May 2026 09:00:00 GMT"',
        '</api/replay/get/7/render>; rel="memento"; datetime="Mon, 11 May 2026 10:00:00 GMT"',
    ]


def test_replay_timemap_can_return_cdxj_format() -> None:
    client = TestClient(create_app())
    older_post = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://www.example.com/path/page?b=2&a=1",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
            "http_status": 201,
            "response_headers_json": {"Content-Type": "text/html; charset=utf-8"},
        },
    )()
    newer_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://www.example.com/path/page?b=2&a=1",
            "finished_at": datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
            "started_at": None,
            "http_status": 200,
            "response_headers_json": {"Content-Type": "application/json"},
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", newer_get), ("post", older_post)]),
    ):
        response = client.get(
            "/api/replay/timemap?url=https%3A%2F%2Fwww.example.com%2Fpath%2Fpage%3Fb%3D2%26a%3D1&format=cdxj"
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/cdxj+plain")
    lines = response.text.splitlines()
    assert len(lines) == 2
    older_prefix, older_timestamp, older_json = lines[0].split(" ", 2)
    newer_prefix, newer_timestamp, newer_json = lines[1].split(" ", 2)
    assert older_prefix == "com,example,www)/path/page?a=1&b=2"
    assert older_timestamp == "20260511090000"
    assert newer_prefix == "com,example,www)/path/page?a=1&b=2"
    assert newer_timestamp == "20260511100000"
    assert json.loads(older_json) == {
        "url": "https://www.example.com/path/page?b=2&a=1",
        "mime": "text/html",
        "status": "201",
        "memento_url": "/api/replay/post/8/render",
        "capture_kind": "post",
        "capture_id": 8,
    }
    assert json.loads(newer_json) == {
        "url": "https://www.example.com/path/page?b=2&a=1",
        "mime": "application/json",
        "status": "200",
        "memento_url": "/api/replay/get/7/render",
        "capture_kind": "get",
        "capture_id": 7,
    }


def test_cdxj_lookup_key_evidence_builds_compact_url_time_key_without_raw_url() -> None:
    evidence = cdxj_lookup_key_evidence(
        "https://例え.テスト:8443/path/page?PHPSESSID=drop&utm_source=x&b=2&a=1&id=keep",
        capture_datetime=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
    )
    urlkey = "xn--zckzah,xn--r8jz45g:8443)/path/page?a=1&b=2&id=keep"

    assert evidence == {
        "profile": "pywb-cdxj-inspired-replay-lookup-key-v1",
        "source": "replay.memento.cdxj_lookup_key_evidence",
        "lookup_scope": "urlkey_timestamp",
        "urlkey": urlkey,
        "timestamp": "20260511093000",
        "lookup_key": f"{urlkey} 20260511093000",
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "raw_url_persisted": False,
        "limitations": [
            "diagnostic_lookup_key_only",
            "not_runtime_lookup",
            "not_global_cdx_server",
            "not_warc_record_locator",
            "not_access_control_decision",
        ],
    }
    dumped = json.dumps(evidence)
    assert "https://" not in dumped
    assert "PHPSESSID" not in dumped


def test_replay_cdxj_lookup_key_route_returns_diagnostic_evidence() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/replay/cdxj-lookup-key?url=https%3A%2F%2Fwww.example.com%2Fpath%2Fpage%3Fb%3D2%26a%3D1"
        "&datetime=2026-05-11T09%3A30%3A00Z"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["profile"] == "pywb-cdxj-inspired-replay-lookup-key-v1"
    assert payload["urlkey"] == "com,example,www)/path/page?a=1&b=2"
    assert payload["timestamp"] == "20260511093000"
    assert payload["lookup_key"] == "com,example,www)/path/page?a=1&b=2 20260511093000"
    assert payload["raw_url_persisted"] is False


def test_replay_cdxj_lookup_key_route_rejects_invalid_datetime() -> None:
    client = TestClient(create_app())

    response = client.get("/api/replay/cdxj-lookup-key?url=https%3A%2F%2Fexample.com%2Fpage&datetime=not-a-date")

    assert response.status_code == 400
    assert response.json() == {"detail": "invalid cdxj lookup datetime"}


def test_replay_urlkey_index_plan_sizes_persistent_lookup_without_raw_urls() -> None:
    result = replay_urlkey_index_plan(
        expected_url_count=1_000_000_000,
        expected_capture_count=100_000_000_000,
        average_index_record_bytes=192,
        average_latest_pointer_bytes=80,
        shard_count=2048,
    )

    assert result == {
        "profile": "pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1",
        "source": "replay.memento.replay_urlkey_index_plan",
        "index_model": "persistent_urlkey_timestamp_capture_lookup",
        "expected_url_count": 1_000_000_000,
        "expected_capture_count": 100_000_000_000,
        "mean_captures_per_url": 100.0,
        "key_shape": {
            "partition_key": "urlkey_hash_prefix",
            "sort_key_fields": ["urlkey", "timestamp", "capture_kind", "capture_id"],
            "lookup_patterns": ["exact_urlkey_nearest_timestamp", "urlkey_prefix_range"],
            "timestamp_order": "ascending_cdxj_timestamp",
            "canonicalization": "scheduler.url_identity.surt_canonical_key",
        },
        "index_record_fields": [
            "urlkey",
            "timestamp",
            "capture_kind",
            "capture_id",
            "status",
            "mime",
            "digest",
            "warc_filename",
            "warc_offset",
            "warc_length",
        ],
        "capture_index": {
            "average_record_bytes": 192,
            "estimated_bytes": 19_200_000_000_000,
            "estimated_tebibytes": 17.462,
            "shard_count": 2048,
            "per_shard_capture_count": 48_828_125,
            "per_shard_estimated_bytes": 9_375_000_000,
            "per_shard_estimated_gibibytes": 8.731,
        },
        "latest_pointer_index": {
            "average_record_bytes": 80,
            "estimated_bytes": 80_000_000_000,
            "estimated_gibibytes": 74.506,
            "per_shard_url_count": 488_282,
            "per_shard_estimated_bytes": 39_062_560,
            "per_shard_estimated_mibibytes": 37.253,
        },
        "raw_url_persisted": False,
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "minimal_persisted_index_exists",
            "not_latest_pointer_index",
            "not_global_cdx_server",
            "not_warc_record_locator_source_of_truth",
            "not_access_control_decision",
            "surt_lookup_key_runtime",
        ],
    }


def test_replay_urlkey_index_plan_route_returns_capacity_diagnostic() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/replay/urlkey-index-plan"
        "?expected_url_count=1000000000"
        "&expected_capture_count=100000000000"
        "&average_index_record_bytes=192"
        "&average_latest_pointer_bytes=80"
        "&shard_count=2048"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["profile"] == "pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1"
    assert payload["capture_index"]["estimated_tebibytes"] == 17.462
    assert payload["latest_pointer_index"]["estimated_gibibytes"] == 74.506
    assert payload["limitations"] == [
        "capacity_plan_only",
        "minimal_persisted_index_exists",
        "not_latest_pointer_index",
        "not_global_cdx_server",
        "not_warc_record_locator_source_of_truth",
        "not_access_control_decision",
        "surt_lookup_key_runtime",
    ]


def test_replay_urlkey_index_plan_route_rejects_invalid_counts() -> None:
    client = TestClient(create_app())

    response = client.get("/api/replay/urlkey-index-plan?expected_url_count=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "expected_url_count must be >= 1"}


def test_replay_lookup_profile_summarizes_url_time_lookup_without_payload_or_artifact_paths() -> None:
    client = TestClient(create_app())
    older_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://www.example.com/path/page?b=2&a=1",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
            "http_status": 200,
            "response_headers_json": {"Content-Type": "text/html"},
            "artifact_storage_path": "/must/not/copy",
        },
    )()
    newer_post = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://www.example.com/path/page?b=2&a=1",
            "finished_at": datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
            "started_at": None,
            "http_status": 201,
            "response_headers_json": {"Content-Type": "application/json"},
            "response_artifact_storage_path": "/must/not/copy/post",
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._memento_captures_for_url",
        return_value=[("post", newer_post), ("get", older_get)],
    ):
        response = client.get(
            "/api/replay/lookup-profile"
            "?url=https%3A%2F%2Fwww.example.com%2Fpath%2Fpage%3Fb%3D2%26a%3D1"
            "&datetime=2026-05-11T10%3A00%3A00Z"
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload == {
        "profile": "openwayback-outbackcdx-inspired-replay-lookup-profile-v1",
        "source": "replay_memento_capture_lookup",
        "index_source": "capture_table_scan",
        "lookup_scope": "urlkey_timestamp",
        "urlkey": "com,example,www)/path/page?a=1&b=2",
        "urlkey_hash_prefix": hashlib.sha256(b"com,example,www)/path/page?a=1&b=2").hexdigest()[:16],
        "requested_timestamp": "20260511100000",
        "capture_count": 2,
        "capture_kind_counts": {"get": 1, "post": 1},
        "datetime_range": {
            "first": "Mon, 11 May 2026 09:00:00 GMT",
            "latest": "Mon, 11 May 2026 11:00:00 GMT",
        },
        "nearest_memento": {
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 09:00:00 GMT",
            "memento_url": "/api/replay/get/7/render",
            "lookup_key": "com,example,www)/path/page?a=1&b=2 20260511090000",
        },
        "latest_memento": {
            "capture_kind": "post",
            "capture_id": 8,
            "datetime": "Mon, 11 May 2026 11:00:00 GMT",
            "memento_url": "/api/replay/post/8/render",
            "lookup_key": "com,example,www)/path/page?a=1&b=2 20260511110000",
        },
        "formats": ["json", "link", "cdxj", "ndjson"],
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "limitations": [
            "compact_profile_only",
            "bounded_current_lookup_only",
            "capture_table_scan_fallback",
            "not_global_cdx_server",
            "not_warc_record_locator",
            "not_access_control_decision",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    dumped = json.dumps(payload)
    assert "https://www.example.com" not in dumped
    assert "/must/not/copy" not in dumped


def test_replay_lookup_profile_prefers_persisted_urlkey_index_when_available() -> None:
    client = TestClient(create_app())
    index_rows = [
        ReplayUrlkeyCaptureIndex(
            urlkey_hash_prefix="8e6cfded021da1c2",
            urlkey="com,example,www)/path/page?a=1&b=2",
            timestamp="20260511090000",
            capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            capture_kind="get",
            capture_id=7,
            http_status=200,
            mime="text/html",
            digest="a" * 64,
        ),
        ReplayUrlkeyCaptureIndex(
            urlkey_hash_prefix="8e6cfded021da1c2",
            urlkey="com,example,www)/path/page?a=1&b=2",
            timestamp="20260511110000",
            capture_datetime=datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
            capture_kind="post",
            capture_id=8,
            http_status=201,
            mime="application/json",
            digest="b" * 64,
        ),
    ]

    with (
        patch("webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries") as mock_index,
        patch("webarchiver.api.routes_replay._memento_captures_for_url", return_value=[]) as mock_capture_scan,
    ):
        mock_index.return_value = [
            type("IndexEntry", (), {"timemap_entry": entry, "index_row": row})()
            for row, entry in [
                (
                    index_rows[0],
                    {
                        "capture_kind": "get",
                        "capture_id": 7,
                        "datetime": "Mon, 11 May 2026 09:00:00 GMT",
                        "memento_url": "/api/replay/get/7/render",
                    },
                ),
                (
                    index_rows[1],
                    {
                        "capture_kind": "post",
                        "capture_id": 8,
                        "datetime": "Mon, 11 May 2026 11:00:00 GMT",
                        "memento_url": "/api/replay/post/8/render",
                    },
                ),
            ]
        ]
        response = client.get(
            "/api/replay/lookup-profile"
            "?url=https%3A%2F%2Fwww.example.com%2Fpath%2Fpage%3Fb%3D2%26a%3D1"
            "&datetime=2026-05-11T10%3A00%3A00Z"
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == "replay_urlkey_capture_index"
    assert payload["index_source"] == "persisted_urlkey_index"
    assert payload["capture_count"] == 2
    assert payload["nearest_memento"]["lookup_key"] == "com,example,www)/path/page?a=1&b=2 20260511090000"
    assert payload["latest_memento"]["lookup_key"] == "com,example,www)/path/page?a=1&b=2 20260511110000"
    assert "not_persisted_cdx_index" not in payload["limitations"]
    assert "not_warc_record_locator" in payload["limitations"]
    mock_capture_scan.assert_not_called()


def test_replay_timegate_preview_selects_nearest_memento_without_redirect_or_payload() -> None:
    client = TestClient(create_app())
    older_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://www.example.com/path/page?b=2&a=1",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
            "http_status": 200,
            "response_headers_json": {"Content-Type": "text/html"},
            "artifact_storage_path": "/must/not/copy/get",
        },
    )()
    newer_post = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://www.example.com/path/page?b=2&a=1",
            "finished_at": datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
            "started_at": None,
            "http_status": 201,
            "response_headers_json": {"Content-Type": "application/json"},
            "response_artifact_storage_path": "/must/not/copy/post",
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._memento_captures_for_url",
        return_value=[("get", older_get), ("post", newer_post)],
    ):
        response = client.get(
            "/api/replay/timegate-preview"
            "?url=https%3A%2F%2Fwww.example.com%2Fpath%2Fpage%3Fb%3D2%26a%3D1"
            "&datetime=2026-05-11T10%3A20%3A00Z"
        )

    assert response.status_code == 200
    payload = response.json()
    urlkey = "com,example,www)/path/page?a=1&b=2"
    assert payload == {
        "profile": "memento-pywb-openwayback-inspired-replay-timegate-preview-v1",
        "source": "replay_memento_capture_lookup",
        "index_source": "capture_table_scan",
        "lookup_scope": "urlkey_nearest_memento_preview",
        "urlkey": urlkey,
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "requested_timestamp": "20260511102000",
        "capture_count": 2,
        "selected_memento": {
            "capture_kind": "post",
            "capture_id": 8,
            "datetime": "Mon, 11 May 2026 11:00:00 GMT",
            "memento_url": "/api/replay/post/8/render",
            "lookup_key": f"{urlkey} 20260511110000",
        },
        "selection_policy": "nearest_datetime",
        "redirect_status_if_executed": 302,
        "raw_url_persisted": False,
        "payload_bytes_returned": False,
        "execution_policy": {"redirect": False, "read_only": True},
        "limitations": [
            "read_only_timegate_preview",
            "bounded_current_lookup_only",
            "capture_table_scan_fallback",
            "not_redirect_response",
            "not_global_cdx_server",
            "not_warc_record_locator",
            "not_access_control_decision",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    dumped = json.dumps(payload)
    assert "https://www.example.com" not in dumped
    assert "/must/not/copy" not in dumped


def test_replay_timegate_preview_prefers_persisted_urlkey_index_when_available() -> None:
    client = TestClient(create_app())
    indexed_entries = [
        SimpleNamespace(
            timemap_entry={
                "capture_kind": "get",
                "capture_id": 7,
                "datetime": "Mon, 11 May 2026 09:00:00 GMT",
                "memento_url": "/api/replay/get/7/render",
            },
            index_row=ReplayUrlkeyCaptureIndex(
                urlkey_hash_prefix="unused",
                urlkey="com,example)/page",
                timestamp="20260511090000",
                capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                capture_kind="get",
                capture_id=7,
                http_status=200,
                mime="text/html",
            ),
        ),
        SimpleNamespace(
            timemap_entry={
                "capture_kind": "post",
                "capture_id": 8,
                "datetime": "Mon, 11 May 2026 11:00:00 GMT",
                "memento_url": "/api/replay/post/8/render",
            },
            index_row=ReplayUrlkeyCaptureIndex(
                urlkey_hash_prefix="unused",
                urlkey="com,example)/page",
                timestamp="20260511110000",
                capture_datetime=datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
                capture_kind="post",
                capture_id=8,
                http_status=201,
                mime="application/json",
            ),
        ),
    ]

    with (
        patch("webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries", return_value=indexed_entries),
        patch("webarchiver.api.routes_replay._memento_captures_for_url", return_value=[]) as mock_capture_scan,
    ):
        response = client.get(
            "/api/replay/timegate-preview?url=https%3A%2F%2Fexample.com%2Fpage",
            headers={"Accept-Datetime": "Mon, 11 May 2026 10:20:00 GMT"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["source"] == "replay_urlkey_capture_index"
    assert payload["index_source"] == "persisted_urlkey_index"
    assert payload["capture_count"] == 2
    assert payload["selected_memento"]["lookup_key"] == "com,example)/page 20260511110000"
    assert payload["execution_policy"] == {"redirect": False, "read_only": True}
    assert "persisted_urlkey_index_metadata_only" in payload["limitations"]
    assert "capture_table_scan_fallback" not in payload["limitations"]
    mock_capture_scan.assert_not_called()


def test_replay_timegate_preview_rejects_invalid_datetime() -> None:
    client = TestClient(create_app())

    response = client.get("/api/replay/timegate-preview?url=https%3A%2F%2Fexample.com%2Fpage&datetime=not-a-date")

    assert response.status_code == 400
    assert response.json() == {"detail": "invalid memento datetime"}


def test_replay_timemap_prefers_persisted_urlkey_index_when_available() -> None:
    client = TestClient(create_app())
    indexed_entries = [
        SimpleNamespace(
            timemap_entry={
                "capture_kind": "get",
                "capture_id": 7,
                "datetime": "Mon, 11 May 2026 09:00:00 GMT",
                "memento_url": "/api/replay/get/7/render",
            },
            index_row=ReplayUrlkeyCaptureIndex(
                urlkey_hash_prefix="unused",
                urlkey="com,example)/page",
                timestamp="20260511090000",
                capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                capture_kind="get",
                capture_id=7,
                http_status=200,
                mime="text/html",
            ),
            http_status=200,
            mime="text/html",
            digest="a" * 64,
        )
    ]

    with (
        patch("webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries", return_value=indexed_entries),
        patch("webarchiver.api.routes_replay._memento_captures_for_url", return_value=[]) as mock_capture_scan,
    ):
        response = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage")

    assert response.status_code == 200
    assert response.json()["mementos"] == [
        {
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 09:00:00 GMT",
            "memento_url": "/api/replay/get/7/render",
        }
    ]
    mock_capture_scan.assert_not_called()


def test_replay_timegate_prefers_persisted_urlkey_index_when_available() -> None:
    client = TestClient(create_app())
    indexed_entries = [
        SimpleNamespace(
            timemap_entry={
                "capture_kind": "get",
                "capture_id": 7,
                "datetime": "Mon, 11 May 2026 09:00:00 GMT",
                "memento_url": "/api/replay/get/7/render",
            },
            index_row=ReplayUrlkeyCaptureIndex(
                urlkey_hash_prefix="unused",
                urlkey="com,example)/page",
                timestamp="20260511090000",
                capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                capture_kind="get",
                capture_id=7,
                http_status=200,
                mime="text/html",
            ),
            http_status=200,
            mime="text/html",
            digest="a" * 64,
        )
    ]

    with (
        patch("webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries", return_value=indexed_entries),
        patch("webarchiver.api.routes_replay._memento_captures_for_url", return_value=[]) as mock_capture_scan,
    ):
        response = client.get(
            "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage",
            headers={"Accept-Datetime": "Mon, 11 May 2026 09:10:00 GMT"},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == "/api/replay/get/7/render"
    assert '</api/replay/get/7/render>; rel="memento"; datetime="Mon, 11 May 2026 09:00:00 GMT"' in response.headers["link"]
    mock_capture_scan.assert_not_called()


def test_replay_timegate_uses_nearest_persisted_urlkey_lookup_before_full_timemap() -> None:
    client = TestClient(create_app())
    nearest_entry = SimpleNamespace(
        timemap_entry={
            "capture_kind": "post",
            "capture_id": 8,
            "datetime": "Mon, 11 May 2026 11:00:00 GMT",
            "memento_url": "/api/replay/post/8/render",
        },
        index_row=ReplayUrlkeyCaptureIndex(
            urlkey_hash_prefix="unused",
            urlkey="com,example)/page",
            timestamp="20260511110000",
            capture_datetime=datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
            capture_kind="post",
            capture_id=8,
            http_status=201,
            mime="application/json",
        ),
        distance_seconds=2400,
        lookup_evidence={"raw_url_returned": False},
    )

    with (
        patch("webarchiver.api.routes_replay.replay_urlkey_index_nearest_entry", return_value=nearest_entry) as mock_nearest,
        patch("webarchiver.api.routes_replay.replay_urlkey_index_timemap_entries") as mock_timemap,
        patch("webarchiver.api.routes_replay._memento_captures_for_url", return_value=[]) as mock_capture_scan,
    ):
        response = client.get(
            "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage",
            headers={"Accept-Datetime": "Mon, 11 May 2026 10:20:00 GMT"},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == "/api/replay/post/8/render"
    assert '</api/replay/post/8/render>; rel="memento"; datetime="Mon, 11 May 2026 11:00:00 GMT"' in response.headers["link"]
    mock_nearest.assert_called_once()
    assert mock_nearest.call_args.kwargs["capture_datetime"] == datetime(2026, 5, 11, 10, 20, tzinfo=UTC)
    mock_timemap.assert_not_called()
    mock_capture_scan.assert_not_called()


def test_replay_readiness_profile_summarizes_uri_m_replay_without_payload_urls_or_artifact_paths() -> None:
    db = MagicMock()
    package = {
        "manifest": {
            "capture": {
                "kind": "get",
                "id": 7,
                "final_url": "https://example.com/private/page",
            }
        },
        "replay_ready": False,
        "replay_qa": {
            "qa_version": "2026-05-16.1",
            "status": "failed",
            "failures": ["missing_response_artifact"],
        },
        "replay_interpretation": {
            "dependency_indexes": [
                {
                    "artifact_id": 3,
                    "index": {
                        "rewrite_decision": {
                            "mode": "html",
                            "should_rewrite": True,
                            "reason": "content_type_html",
                        },
                        "dependencies": [
                            {
                                "source": "html_attr:src",
                                "resolved_url": "https://cdn.example.com/logo.png",
                            },
                            {
                                "source": "html_attr:href",
                                "resolved_url": "https://example.com/styles.css",
                            },
                        ],
                    },
                }
            ],
            "dependency_index_failures": ["artifact 9 could not be read: /must/not/copy"],
            "dependency_qa": {
                "status": "failed",
                "checked_dependency_count": 2,
                "archived_dependency_count": 1,
                "missing_dependency_count": 1,
                "missing_dependencies": [{"resolved_url": "https://cdn.example.com/logo.png"}],
                "missing_by_source": [{"source": "html_attr:src", "count": 1}],
            },
        },
        "portable_formats": {
            "warc": {"status": "ready"},
            "wacz": {
                "status": "package_endpoint_ready",
                "component_descriptors": {
                    "warc_records": {"status": "generated"},
                    "cdxj_index": {"status": "generated", "source_artifact_storage_path": "/must/not/copy"},
                    "pages_manifest": {"status": "generated"},
                    "datapackage_manifest": {"status": "generated"},
                    "datapackage_digest": {"status": "generated"},
                },
            },
        },
    }
    capture = type(
        "Capture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/private/page",
            "started_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        },
    )()

    with (
        patch("webarchiver.api.routes_replay.build_capture_export_package", return_value=package) as mock_package,
        patch("webarchiver.api.routes_replay._capture_row", return_value=capture),
    ):
        result = replay_readiness_profile("get", 7, db=db)

    assert result == {
        "profile": "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1",
        "source": "capture_export_package_and_memento_headers",
        "capture": {"kind": "get", "id": 7},
        "original_url_hash_prefix": hashlib.sha256(b"https://example.com/private/page").hexdigest()[:16],
        "memento": {
            "status": "uri_m_headers_ready",
            "memento_datetime_present": True,
            "link_relation_count": 6,
            "timegate_relation_present": True,
            "timemap_relation_count": 4,
        },
        "replay_ready": False,
        "replay_qa": {
            "status": "failed",
            "failure_count": 1,
            "qa_version": "2026-05-16.1",
        },
        "rewrite_profile": {
            "mode_counts": {"html": 1},
            "rewritable_artifact_count": 1,
            "pass_through_artifact_count": 0,
        },
        "dependency_profile": {
            "dependency_index_count": 1,
            "dependency_index_failure_count": 1,
            "checked_dependency_count": 2,
            "archived_dependency_count": 1,
            "missing_dependency_count": 1,
            "missing_by_source": [{"source": "html_attr:src", "count": 1}],
        },
        "portable_format_profile": {
            "warc_status": "ready",
            "wacz_status": "package_endpoint_ready",
            "wacz_component_status_counts": {"generated": 5},
        },
        "limitations": [
            "compact_profile_only",
            "single_capture_only",
            "not_full_browser_replay",
            "not_full_wacz_schema_validation",
            "not_access_control_decision",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    mock_package.assert_called_once_with(db, capture_kind="get", capture_id=7)
    dumped = json.dumps(result)
    assert "https://example.com/private/page" not in dumped
    assert "https://cdn.example.com/logo.png" not in dumped
    assert "/must/not/copy" not in dumped


def test_replay_timemap_can_return_ndjson_format() -> None:
    client = TestClient(create_app())
    older_post = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()
    newer_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", newer_get), ("post", older_post)]),
    ):
        response = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {
            "original_url": "https://example.com/page",
            "capture_kind": "post",
            "capture_id": 8,
            "datetime": "Mon, 11 May 2026 09:00:00 GMT",
            "memento_url": "/api/replay/post/8/render",
        },
        {
            "original_url": "https://example.com/page",
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 10:00:00 GMT",
            "memento_url": "/api/replay/get/7/render",
        },
    ]


def test_replay_timemap_accept_header_can_select_link_format() -> None:
    client = TestClient(create_app())
    capture = type(
        "Capture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", capture)]),
    ):
        response = client.get(
            "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
            headers={"Accept": "application/link-format"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/link-format")
    assert '<https://example.com/page>; rel="original"' in response.text


def test_replay_timemap_accept_header_can_select_ndjson_format() -> None:
    client = TestClient(create_app())
    capture = type(
        "Capture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", capture)]),
    ):
        response = client.get(
            "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
            headers={"Accept": "application/x-ndjson"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {
            "original_url": "https://example.com/page",
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 09:30:00 GMT",
            "memento_url": "/api/replay/get/7/render",
        }
    ]


def test_replay_timemap_accept_header_honors_quality_values() -> None:
    client = TestClient(create_app())
    capture = type(
        "Capture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", capture)]),
    ):
        response = client.get(
            "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
            headers={"Accept": "application/json;q=0.1, application/x-ndjson;q=0.9"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert [json.loads(line) for line in response.text.splitlines()] == [
        {
            "original_url": "https://example.com/page",
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 09:30:00 GMT",
            "memento_url": "/api/replay/get/7/render",
        }
    ]


def test_replay_timemap_explicit_format_overrides_accept_header() -> None:
    client = TestClient(create_app())
    capture = type(
        "Capture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._fallback_timemap_records_for_url",
        return_value=_fallback_records([("get", capture)]),
    ):
        response = client.get(
            "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=json",
            headers={"Accept": "application/link-format"},
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["timemap_format"] == "application/json"


def test_replay_timemap_rejects_unknown_format() -> None:
    client = TestClient(create_app())

    response = client.get("/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=xml")

    assert response.status_code == 400
    assert response.json() == {"detail": "unsupported timemap format"}


def test_replay_timegate_redirects_to_memento_closest_to_accept_datetime() -> None:
    client = TestClient(create_app())
    older_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()
    newer_post = type(
        "PostCapture",
        (),
        {
            "id": 8,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._memento_captures_for_url",
        return_value=[("get", older_get), ("post", newer_post)],
    ):
        response = client.get(
            "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage",
            headers={"Accept-Datetime": "Mon, 11 May 2026 09:45:00 GMT"},
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == "/api/replay/post/8/render"
    assert "content-location" not in response.headers
    assert "memento-datetime" not in response.headers
    assert response.headers["vary"] == "accept-datetime"
    assert '<https://example.com/page>; rel="original"' in response.headers["link"]
    assert '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timemap"; type="application/json"' in response.headers["link"]
    assert (
        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link>; rel="timemap"; '
        'type="application/link-format"'
    ) in response.headers["link"]
    assert (
        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=cdxj>; rel="timemap"; '
        'type="application/cdxj+plain"'
    ) in response.headers["link"]
    assert (
        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson>; rel="timemap"; '
        'type="application/x-ndjson"'
    ) in response.headers["link"]
    assert '</api/replay/post/8/render>; rel="memento"; datetime="Mon, 11 May 2026 10:00:00 GMT"' in response.headers["link"]


def test_replay_timegate_accepts_explicit_datetime_query_parameter() -> None:
    client = TestClient(create_app())
    older_get = type(
        "GetCapture",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()
    newer_get = type(
        "GetCapture",
        (),
        {
            "id": 8,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
            "started_at": None,
        },
    )()

    with patch(
        "webarchiver.api.routes_replay._memento_captures_for_url",
        return_value=[("get", newer_get), ("get", older_get)],
    ):
        response = client.get(
            "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage&datetime=Mon%2C%2011%20May%202026%2009%3A10%3A00%20GMT",
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"] == "/api/replay/get/7/render"
    assert "memento-datetime" not in response.headers
    assert '</api/replay/get/7/render>; rel="memento"; datetime="Mon, 11 May 2026 09:00:00 GMT"' in response.headers["link"]


def test_replay_timegate_returns_404_when_original_url_has_no_mementos() -> None:
    client = TestClient(create_app())

    with patch("webarchiver.api.routes_replay._memento_captures_for_url", return_value=[]):
        response = client.get(
            "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fmissing",
            headers={"Accept-Datetime": "Mon, 11 May 2026 09:45:00 GMT"},
            follow_redirects=False,
        )

    assert response.status_code == 404
    assert response.json() == {"detail": "memento not found"}


def test_replay_timegate_rejects_invalid_datetime() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage&datetime=not-a-date",
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "invalid memento datetime"}


def test_replay_render_rewrites_capture_html() -> None:
    client = TestClient(create_app())
    capture = type("CaptureRow", (), {"id": 4, "final_url": "https://example.com/page", "is_deleted": False})()

    with patch("webarchiver.api.routes_replay.service.render_capture", return_value='<html><head></head><body><img src="/logo.png"></body></html>'), patch(
        "webarchiver.api.routes_replay._capture_row",
        return_value=capture,
    ):
        response = client.get("/api/replay/get/4/render")

    assert response.status_code == 200
    assert "/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Flogo.png" in response.text
    assert "data-webarchiver-replay-runtime" in response.text


def test_replay_render_exposes_minimal_memento_headers() -> None:
    client = TestClient(create_app())
    capture = type(
        "CaptureRow",
        (),
        {
            "id": 4,
            "final_url": "https://example.com/page",
            "is_deleted": False,
            "started_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        },
    )()

    with patch("webarchiver.api.routes_replay.service.render_capture", return_value="<html><body>saved</body></html>"), patch(
        "webarchiver.api.routes_replay._capture_row",
        return_value=capture,
    ):
        response = client.get("/api/replay/get/4/render")

    assert response.status_code == 200
    assert response.headers["Memento-Datetime"] == "Mon, 11 May 2026 09:30:00 GMT"
    assert '<https://example.com/page>; rel="original"' in response.headers["Link"]
    assert '</api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timegate"' in response.headers["Link"]
    assert '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timemap"; type="application/json"' in response.headers["Link"]
    assert (
        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link>; rel="timemap"; '
        'type="application/link-format"'
    ) in response.headers["Link"]
    assert (
        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=cdxj>; rel="timemap"; '
        'type="application/cdxj+plain"'
    ) in response.headers["Link"]
    assert (
        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson>; rel="timemap"; '
        'type="application/x-ndjson"'
    ) in response.headers["Link"]


def test_replay_resource_returns_404_when_resource_not_archived() -> None:
    client = TestClient(create_app())

    with patch("webarchiver.api.routes_replay._capture_row", return_value=object()), patch(
        "webarchiver.api.routes_replay._response_capture_for_url",
        return_value=None,
    ), patch(
        "webarchiver.api.routes_replay._pending_response_for_parent_capture",
        return_value=None,
    ):
        response = client.get("/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Fmissing.png")

    assert response.status_code == 404
    assert response.json() == {"detail": "replay resource not archived"}


def test_replay_resource_serves_archived_get_artifact() -> None:
    artifact = type("Artifact", (), {"id": 8, "storage_path": "get-artifacts/logo.png", "content_type_code": None})()
    capture = type(
        "Capture",
        (),
        {
            "id": 6,
            "kind": "get",
            "final_url": "https://example.com/logo.png",
            "artifact_id": 8,
            "content_type_code": None,
        },
    )()
    db = MagicMock()

    with patch("webarchiver.api.routes_replay._response_capture_for_url", return_value=capture), patch(
        "webarchiver.api.routes_replay._capture_row",
        return_value=object(),
    ), patch(
        "webarchiver.api.routes_replay._artifact_row",
        return_value=artifact,
    ), patch("webarchiver.api.routes_replay._read_artifact_bytes", return_value=b"image-bytes"):
        response = replay_resource("get", 4, "https://example.com/logo.png", db=db)

    assert response.body == b"image-bytes"


def test_replay_resource_rewrites_html_like_artifact_without_content_type() -> None:
    artifact = type("Artifact", (), {"id": 8, "storage_path": "get-artifacts/page.bin", "content_type_code": None})()
    capture = type(
        "Capture",
        (),
        {
            "id": 6,
            "kind": "get",
            "final_url": "https://example.com/page",
            "artifact_id": 8,
            "content_type_code": None,
        },
    )()
    db = MagicMock()

    with patch("webarchiver.api.routes_replay._response_capture_for_url", return_value=capture), patch(
        "webarchiver.api.routes_replay._capture_row",
        return_value=object(),
    ), patch(
        "webarchiver.api.routes_replay._artifact_row",
        return_value=artifact,
    ), patch(
        "webarchiver.api.routes_replay._read_artifact_bytes",
        return_value=b'<html><head></head><body><img src="/logo.png"></body></html>',
    ):
        response = replay_resource("get", 4, "https://example.com/page", db=db)

    assert b"/api/replay/get/6/resource?url=https%3A%2F%2Fexample.com%2Flogo.png" in response.body
    assert b"data-webarchiver-replay-runtime" in response.body


def test_replay_resource_serves_parent_scoped_pending_network_response_when_no_committed_capture() -> None:
    parent_capture = type(
        "ParentCapture",
        (),
        {
            "id": 4,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        },
    )()
    pending_response = type(
        "PendingResponse",
        (),
        {
            "id": 12,
            "url": "https://cdn.example.com/app.js",
            "source_capture_kind": "get",
            "source_capture_id": 4,
            "content_type": "application/javascript",
            "headers_json": {"content-type": "application/javascript"},
            "body_bytes": b"console.log('from-parent-capture')",
            "used_at": None,
        },
    )()
    db = _FakeReplayDb({PendingNetworkResponse: pending_response})

    with patch("webarchiver.api.routes_replay._capture_row", return_value=parent_capture), patch(
        "webarchiver.api.routes_replay._response_capture_for_url",
        return_value=None,
    ):
        response = replay_resource("get", 4, "https://cdn.example.com/app.js", db=db)

    assert response.body == b"console.log('from-parent-capture')"
    assert response.headers["content-type"].startswith("application/javascript")
    assert pending_response.used_at is None


def test_replay_resource_decodes_compressed_parent_scoped_pending_network_response() -> None:
    parent_capture = type(
        "ParentCapture",
        (),
        {
            "id": 4,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        },
    )()
    payload = b"console.log('compressed-pending');" * 200
    pending_response = type(
        "PendingResponse",
        (),
        {
            "id": 12,
            "url": "https://cdn.example.com/app.js",
            "source_capture_kind": "get",
            "source_capture_id": 4,
            "content_type": "application/javascript",
            "headers_json": {"content-type": "application/javascript"},
            "body_bytes": encode_pending_response_body(payload, content_type="application/javascript"),
            "used_at": None,
        },
    )()
    db = _FakeReplayDb({PendingNetworkResponse: pending_response})

    with patch("webarchiver.api.routes_replay._capture_row", return_value=parent_capture), patch(
        "webarchiver.api.routes_replay._response_capture_for_url",
        return_value=None,
    ):
        response = replay_resource("get", 4, "https://cdn.example.com/app.js", db=db)

    assert response.body == payload
    assert response.headers["content-type"].startswith("application/javascript")
    assert pending_response.used_at is None


def test_replay_resource_prefers_committed_capture_over_pending_network_response() -> None:
    parent_capture = type(
        "ParentCapture",
        (),
        {
            "id": 4,
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        },
    )()
    committed_capture = type(
        "Capture",
        (),
        {
            "id": 6,
            "kind": "get",
            "final_url": "https://cdn.example.com/app.js",
            "artifact_id": 8,
            "content_type_code": None,
        },
    )()
    artifact = type("Artifact", (), {"id": 8, "storage_path": "get-artifacts/app.js", "content_type_code": None})()
    pending_response = type(
        "PendingResponse",
        (),
        {
            "id": 12,
            "url": "https://cdn.example.com/app.js",
            "source_capture_kind": "get",
            "source_capture_id": 4,
            "content_type": "application/javascript",
            "body_bytes": b"console.log('pending')",
            "used_at": None,
        },
    )()
    db = _FakeReplayDb({PendingNetworkResponse: pending_response})

    with patch("webarchiver.api.routes_replay._capture_row", return_value=parent_capture), patch(
        "webarchiver.api.routes_replay._response_capture_for_url",
        return_value=committed_capture,
    ), patch(
        "webarchiver.api.routes_replay._artifact_row",
        return_value=artifact,
    ), patch("webarchiver.api.routes_replay._read_artifact_bytes", return_value=b"console.log('committed')"):
        response = replay_resource("get", 4, "https://cdn.example.com/app.js", db=db)

    assert response.body == b"console.log('committed')"
    assert pending_response.used_at is None


def test_replay_resource_rewrites_parent_scoped_pending_html_response() -> None:
    parent_capture = type("ParentCapture", (), {"id": 4, "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC)})()
    pending_response = type(
        "PendingResponse",
        (),
        {
            "id": 12,
            "url": "https://example.com/fragment",
            "source_capture_kind": "get",
            "source_capture_id": 4,
            "content_type": "text/html; charset=utf-8",
            "headers_json": {"content-type": "text/html; charset=utf-8"},
            "body_bytes": b'<html><head></head><body><img src="/logo.png"></body></html>',
            "used_at": None,
        },
    )()
    db = _FakeReplayDb({PendingNetworkResponse: pending_response})

    with patch("webarchiver.api.routes_replay._capture_row", return_value=parent_capture), patch(
        "webarchiver.api.routes_replay._response_capture_for_url",
        return_value=None,
    ):
        response = replay_resource("get", 4, "https://example.com/fragment", db=db)

    assert b"/api/replay/get/4/resource?url=https%3A%2F%2Fexample.com%2Flogo.png" in response.body
    assert b"data-webarchiver-replay-runtime" in response.body
    assert pending_response.used_at is None


def test_replay_resource_ignores_pending_response_from_different_parent_capture() -> None:
    parent_capture = type("ParentCapture", (), {"id": 4, "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC)})()
    pending_response = type(
        "PendingResponse",
        (),
        {
            "id": 12,
            "url": "https://cdn.example.com/app.js",
            "source_capture_kind": "get",
            "source_capture_id": 99,
            "content_type": "application/javascript",
            "body_bytes": b"console.log('wrong-parent')",
            "used_at": None,
        },
    )()
    db = _FakeReplayDb({PendingNetworkResponse: pending_response})

    with patch("webarchiver.api.routes_replay._capture_row", return_value=parent_capture), patch(
        "webarchiver.api.routes_replay._response_capture_for_url",
        return_value=None,
    ):
        try:
            replay_resource("get", 4, "https://cdn.example.com/app.js", db=db)
        except HTTPException as exc:
            response = exc

    assert response.status_code == 404
    assert response.detail == "replay resource not archived"
    assert pending_response.used_at is None


def test_replay_resource_lookup_is_scoped_to_parent_capture_datetime() -> None:
    parent_capture = type(
        "ParentCapture",
        (),
        {
            "id": 4,
            "final_url": "https://example.com/page",
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        },
    )()
    db = MagicMock()

    with patch("webarchiver.api.routes_replay._capture_row", return_value=parent_capture), patch(
        "webarchiver.api.routes_replay._response_capture_for_url",
        return_value=None,
    ) as lookup:
        try:
            replay_resource("get", 4, "https://example.com/logo.png", db=db)
        except HTTPException as exc:
            response = exc

    assert response.status_code == 404
    lookup.assert_called_once_with(db, "https://example.com/logo.png", not_after=parent_capture.finished_at)


def test_response_capture_for_url_selects_latest_capture_across_get_and_post() -> None:
    older_get = type(
        "GetCaptureRow",
        (),
        {
            "id": 10,
            "final_url": "https://example.com/api/data.json",
            "finished_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
        },
    )()
    newer_post = type(
        "PostCaptureRow",
        (),
        {
            "id": 4,
            "final_url": "https://example.com/api/data.json",
            "finished_at": datetime(2026, 5, 11, 9, 20, tzinfo=UTC),
        },
    )()
    db = _FakeReplayDb({GetCapture: older_get, PostCapture: newer_post})

    result = _response_capture_for_url(
        db,
        "https://example.com/api/data.json",
        not_after=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
    )

    assert result is newer_post
    assert result.kind == "post"
