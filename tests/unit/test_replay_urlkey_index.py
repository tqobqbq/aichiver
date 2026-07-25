import json
import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import GetCapture, PostCapture, ReplayUrlkeyCaptureIndex
from webarchiver.db.session import Base
from webarchiver.replay.urlkey_index import (
    ReplayUrlkeyIndexPersistenceError,
    build_replay_urlkey_index_values,
    replay_urlkey_index_coverage_profile,
    replay_urlkey_index_nearest_entry,
    replay_urlkey_index_timemap_entries,
    upsert_replay_urlkey_capture_index,
)


def _add_capture_rows(
    db,
    *identities: tuple[str, int],
    deleted: frozenset[tuple[str, int]] = frozenset(),
) -> None:
    captured_at = datetime(2026, 5, 11, 8, 0, tzinfo=UTC)
    for capture_kind, capture_id in identities:
        values = {
            "id": capture_id,
            "url_id": capture_id,
            "script_id": 1,
            "final_url": f"https://example.com/{capture_kind}/{capture_id}",
            "started_at": captured_at,
            "finished_at": captured_at,
            "is_deleted": (capture_kind, capture_id) in deleted,
        }
        if capture_kind == "get":
            db.add(GetCapture(**values))
        else:
            db.add(PostCapture(request_body_id=capture_id, **values))


def test_build_replay_urlkey_index_values_uses_compact_cdxj_identity_without_raw_url() -> None:
    capture = SimpleNamespace(
        id=7,
        url_id=99,
        final_url="https://www.Example.com/path/page?b=2&a=1",
        finished_at=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        started_at=None,
        http_status=200,
        response_headers_json={"Content-Type": "text/html; charset=utf-8"},
    )
    artifact = SimpleNamespace(content_hash="a" * 64)

    values = build_replay_urlkey_index_values(capture, capture_kind="get", artifact=artifact)
    urlkey = "com,example,www)/path/page?a=1&b=2"

    assert values == {
        "urlkey_hash_prefix": hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16],
        "urlkey": urlkey,
        "timestamp": "20260511093000",
        "capture_datetime": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        "capture_kind": "get",
        "capture_id": 7,
        "url_id": 99,
        "http_status": 200,
        "mime": "text/html",
        "digest": "a" * 64,
    }
    dumped = json.dumps(values, default=str)
    assert "https://www.Example.com" not in dumped
    assert "b=2&a=1" not in dumped


def test_replay_urlkey_index_timemap_entries_query_by_canonical_urlkey() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    urlkey = "com,example,www)/path/page?a=1&b=2"
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    with factory() as db:
        _add_capture_rows(
            db,
            ("get", 7),
            ("post", 8),
            ("get", 9),
            ("post", 10),
            deleted=frozenset({("get", 9), ("post", 10)}),
        )
        db.add_all(
            [
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511100000",
                    capture_datetime=datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
                    capture_kind="post",
                    capture_id=8,
                    http_status=201,
                    mime="application/json",
                    digest="b" * 64,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=7,
                    http_status=200,
                    mime="text/html",
                    digest="a" * 64,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511093000",
                    capture_datetime=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=9,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511094500",
                    capture_datetime=datetime(2026, 5, 11, 9, 45, tzinfo=UTC),
                    capture_kind="post",
                    capture_id=10,
                ),
            ]
        )
        db.commit()

        entries = replay_urlkey_index_timemap_entries(
            db,
            "https://www.example.com/path/page?b=2&a=1",
        )

    assert [entry.timemap_entry for entry in entries] == [
        {
            "capture_kind": "get",
            "capture_id": 7,
            "datetime": "Mon, 11 May 2026 09:00:00 GMT",
            "memento_url": "/api/replay/get/7/render",
        },
        {
            "capture_kind": "post",
            "capture_id": 8,
            "datetime": "Mon, 11 May 2026 10:00:00 GMT",
            "memento_url": "/api/replay/post/8/render",
        },
    ]
    assert [entry.http_status for entry in entries] == [200, 201]
    assert [entry.mime for entry in entries] == ["text/html", "application/json"]


def test_replay_urlkey_index_timemap_entries_apply_keyset_cursor() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    urlkey = "com,example)/page"
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    with factory() as db:
        _add_capture_rows(db, ("get", 7), ("get", 9), ("post", 8), ("get", 10))
        db.add_all(
            [
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=7,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=9,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="post",
                    capture_id=8,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511100000",
                    capture_datetime=datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=10,
                ),
            ]
        )
        db.commit()

        entries = replay_urlkey_index_timemap_entries(
            db,
            "https://example.com/page",
            limit=10,
            after=("20260511090000", "get", 7),
        )

    assert [(entry.timemap_entry["capture_kind"], entry.timemap_entry["capture_id"]) for entry in entries] == [
        ("get", 9),
        ("post", 8),
        ("get", 10),
    ]


def test_replay_urlkey_index_nearest_entry_selects_closest_timestamp_without_raw_url() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    urlkey = "com,example,www)/path/page?a=1&b=2"
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    with factory() as db:
        _add_capture_rows(
            db,
            ("get", 7),
            ("post", 8),
            ("get", 9),
            ("post", 10),
            deleted=frozenset({("get", 9), ("post", 10)}),
        )
        db.add_all(
            [
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=7,
                    http_status=200,
                    mime="text/html",
                    digest="a" * 64,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511110000",
                    capture_datetime=datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
                    capture_kind="post",
                    capture_id=8,
                    http_status=201,
                    mime="application/json",
                    digest="b" * 64,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511102000",
                    capture_datetime=datetime(2026, 5, 11, 10, 20, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=9,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511101900",
                    capture_datetime=datetime(2026, 5, 11, 10, 19, tzinfo=UTC),
                    capture_kind="post",
                    capture_id=10,
                ),
            ]
        )
        db.commit()

        selected = replay_urlkey_index_nearest_entry(
            db,
            "https://www.example.com/path/page?b=2&a=1",
            capture_datetime=datetime(2026, 5, 11, 10, 20, tzinfo=UTC),
        )

    assert selected is not None
    assert selected.timemap_entry == {
        "capture_kind": "post",
        "capture_id": 8,
        "datetime": "Mon, 11 May 2026 11:00:00 GMT",
        "memento_url": "/api/replay/post/8/render",
    }
    assert selected.distance_seconds == 2400
    assert selected.http_status == 201
    assert selected.mime == "application/json"
    assert selected.digest == "b" * 64
    assert selected.lookup_evidence == {
        "profile": "outbackcdx-inspired-urlkey-nearest-lookup-v1",
        "lookup_scope": "urlkey_timestamp_nearest",
        "urlkey": urlkey,
        "urlkey_hash_prefix": urlkey_hash_prefix,
        "requested_timestamp": "20260511102000",
        "selected_timestamp": "20260511110000",
        "selected_side": "after",
        "distance_seconds": 2400,
        "raw_url_returned": False,
    }
    dumped = json.dumps(selected.lookup_evidence)
    assert "https://www.example.com" not in dumped
    assert "b=2&a=1" not in dumped


def test_replay_urlkey_index_nearest_entry_prefers_older_capture_on_tie() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    urlkey = "com,example)/page"
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    with factory() as db:
        _add_capture_rows(db, ("get", 7), ("get", 8))
        db.add_all(
            [
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=7,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511110000",
                    capture_datetime=datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=8,
                ),
            ]
        )
        db.commit()

        selected = replay_urlkey_index_nearest_entry(
            db,
            "https://example.com/page",
            capture_datetime=datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
        )

    assert selected is not None
    assert selected.timemap_entry["capture_id"] == 7
    assert selected.lookup_evidence["selected_side"] == "before"
    assert selected.distance_seconds == 3600


def test_replay_urlkey_index_nearest_entry_without_datetime_returns_latest() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    urlkey = "com,example)/page"
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    with factory() as db:
        _add_capture_rows(db, ("get", 7), ("get", 8))
        db.add_all(
            [
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=7,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=urlkey_hash_prefix,
                    urlkey=urlkey,
                    timestamp="20260511110000",
                    capture_datetime=datetime(2026, 5, 11, 11, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=8,
                ),
            ]
        )
        db.commit()

        selected = replay_urlkey_index_nearest_entry(db, "https://example.com/page")

    assert selected is not None
    assert selected.timemap_entry["capture_id"] == 8
    assert selected.distance_seconds is None
    assert selected.lookup_evidence["requested_timestamp"] is None
    assert selected.lookup_evidence["selected_side"] == "latest"


def test_replay_urlkey_index_coverage_profile_samples_recent_captures_without_raw_urls() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    indexed_urlkey = "com,example)/indexed"
    stale_urlkey = "com,example)/stale"
    indexed_hash = hashlib.sha256(indexed_urlkey.encode("utf-8")).hexdigest()[:16]
    stale_hash = hashlib.sha256(stale_urlkey.encode("utf-8")).hexdigest()[:16]
    with factory() as db:
        _add_capture_rows(
            db,
            ("get", 1),
            ("post", 2),
            ("get", 4),
            ("post", 5),
            deleted=frozenset({("get", 4), ("post", 5)}),
        )
        db.add_all(
            [
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=indexed_hash,
                    urlkey=indexed_urlkey,
                    timestamp="20260511100000",
                    capture_datetime=datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=1,
                    url_id=10,
                    http_status=200,
                    mime="text/html",
                    digest="a" * 64,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=stale_hash,
                    urlkey=stale_urlkey,
                    timestamp="20260511090000",
                    capture_datetime=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
                    capture_kind="post",
                    capture_id=2,
                    url_id=20,
                    http_status=200,
                    mime="text/html",
                    digest="b" * 64,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=indexed_hash,
                    urlkey=indexed_urlkey,
                    timestamp="20260511120000",
                    capture_datetime=datetime(2026, 5, 11, 12, 0, tzinfo=UTC),
                    capture_kind="get",
                    capture_id=4,
                ),
                ReplayUrlkeyCaptureIndex(
                    urlkey_hash_prefix=stale_hash,
                    urlkey=stale_urlkey,
                    timestamp="20260511130000",
                    capture_datetime=datetime(2026, 5, 11, 13, 0, tzinfo=UTC),
                    capture_kind="post",
                    capture_id=5,
                ),
            ]
        )
        db.commit()

        capture_one = SimpleNamespace(
            id=1,
            url_id=10,
            final_url="https://example.com/indexed",
            finished_at=datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
            started_at=None,
            http_status=200,
            response_headers_json={"Content-Type": "text/html"},
        )
        capture_two = SimpleNamespace(
            id=2,
            url_id=20,
            final_url="https://example.com/stale",
            finished_at=datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            started_at=None,
            http_status=201,
            response_headers_json={"Content-Type": "text/html"},
        )
        capture_three = SimpleNamespace(
            id=3,
            url_id=30,
            final_url="https://private.example/missing?PHPSESSID=secret",
            finished_at=datetime(2026, 5, 11, 8, 0, tzinfo=UTC),
            started_at=None,
            http_status=200,
            response_headers_json={"Content-Type": "text/html"},
        )
        with patch(
            "webarchiver.replay.urlkey_index._recent_indexable_captures",
            return_value=[("get", capture_one), ("post", capture_two), ("get", capture_three)],
        ):
            result = replay_urlkey_index_coverage_profile(db, limit=10)

    assert result == {
        "profile": "outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1",
        "source": "recent_captures_and_replay_urlkey_capture_index",
        "sample_limit": 10,
        "sampled_capture_count": 3,
        "capture_sample_truncated": False,
        "recent_index_row_count": 2,
        "recent_index_sample_truncated": False,
        "coverage_status": "coverage_gaps_present",
        "coverage_status_counts": {
            "indexed_current": 1,
            "missing_index_row": 1,
            "stale_index_metadata": 1,
        },
        "capture_kind_counts": {"get": 2, "post": 1},
        "coverage_rates": {
            "indexed_current_rate": 0.3333,
            "missing_index_rate": 0.3333,
            "stale_index_metadata_rate": 0.3333,
        },
        "freshness": {
            "latest_sampled_capture_datetime": "2026-05-11T10:00:00+00:00",
            "latest_indexed_capture_datetime": "2026-05-11T10:00:00+00:00",
            "index_lag_seconds": 0,
        },
        "capture_profiles": [
            {
                "capture_kind": "get",
                "capture_id": 1,
                "urlkey_hash_prefix": indexed_hash,
                "timestamp": "20260511100000",
                "capture_datetime": "2026-05-11T10:00:00+00:00",
                "index_row_present": True,
                "coverage_status": "indexed_current",
                "metadata_mismatches": [],
            },
            {
                "capture_kind": "post",
                "capture_id": 2,
                "urlkey_hash_prefix": stale_hash,
                "timestamp": "20260511090000",
                "capture_datetime": "2026-05-11T09:00:00+00:00",
                "index_row_present": True,
                "coverage_status": "stale_index_metadata",
                "metadata_mismatches": ["http_status"],
            },
            {
                "capture_kind": "get",
                "capture_id": 3,
                "urlkey_hash_prefix": hashlib.sha256(
                    "example,private)/missing".encode("utf-8")
                ).hexdigest()[:16],
                "timestamp": "20260511080000",
                "capture_datetime": "2026-05-11T08:00:00+00:00",
                "index_row_present": False,
                "coverage_status": "missing_index_row",
                "metadata_mismatches": [],
            },
        ],
        "limitations": [
            "read_only_coverage_profile",
            "bounded_recent_capture_sample",
            "bounded_recent_index_sample",
            "not_full_index_scan",
            "not_index_repair_job",
            "not_global_cdx_server",
            "not_archive_record_locator",
            "not_payload_validation",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "PHPSESSID=secret" not in dumped


@pytest.mark.parametrize(
    "failure",
    [
        SQLAlchemyError("missing replay index table"),
        ValueError("invalid capture URL"),
    ],
)
def test_upsert_replay_urlkey_capture_index_propagates_every_failure(
    failure: Exception,
) -> None:
    db = MagicMock()

    with patch(
        "webarchiver.replay.urlkey_index._upsert_replay_urlkey_capture_index",
        side_effect=failure,
    ):
        with pytest.raises(type(failure), match=str(failure)):
            upsert_replay_urlkey_capture_index(
                db,
                capture_kind="get",
                capture_id=7,
            )

    db.begin_nested.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_not_called()


def test_strict_upsert_rejects_missing_index_row_before_commit() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.replay.urlkey_index._upsert_replay_urlkey_capture_index",
        return_value=None,
    ):
        with pytest.raises(
            ReplayUrlkeyIndexPersistenceError,
            match="replay index row was not created",
        ):
            upsert_replay_urlkey_capture_index(
                db,
                capture_kind="get",
                capture_id=7,
            )

    db.begin_nested.assert_not_called()
    db.commit.assert_not_called()


def test_upsert_replay_urlkey_capture_index_only_flushes_caller_transaction() -> None:
    db = MagicMock()
    row = SimpleNamespace(id=7)

    with patch(
        "webarchiver.replay.urlkey_index._upsert_replay_urlkey_capture_index",
        return_value=row,
    ):
        assert upsert_replay_urlkey_capture_index(
            db,
            capture_kind="get",
            capture_id=7,
        ) is row

    db.begin_nested.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_not_called()
