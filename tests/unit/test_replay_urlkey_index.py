import json
import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import ReplayUrlkeyCaptureIndex
from webarchiver.replay.urlkey_index import (
    build_replay_urlkey_index_values,
    replay_urlkey_index_timemap_entries,
    upsert_replay_urlkey_capture_index,
)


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
    ReplayUrlkeyCaptureIndex.__table__.create(engine)
    factory = sessionmaker(bind=engine, future=True)
    urlkey = "com,example,www)/path/page?a=1&b=2"
    urlkey_hash_prefix = hashlib.sha256(urlkey.encode("utf-8")).hexdigest()[:16]
    with factory() as db:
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


def test_upsert_replay_urlkey_capture_index_rolls_back_only_nested_transaction_on_index_error() -> None:
    db = MagicMock()
    nested = MagicMock()
    db.begin_nested.return_value = nested

    with patch(
        "webarchiver.replay.urlkey_index._upsert_replay_urlkey_capture_index",
        side_effect=SQLAlchemyError("missing replay index table"),
    ):
        assert upsert_replay_urlkey_capture_index(db, capture_kind="get", capture_id=7) is None

    db.begin_nested.assert_called_once_with()
    nested.rollback.assert_called_once_with()
    nested.commit.assert_not_called()
    db.rollback.assert_not_called()
