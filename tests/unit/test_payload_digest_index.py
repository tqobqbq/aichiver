import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
import pytest

from webarchiver.application.payload_digest_index import (
    build_capture_payload_digest_index_values,
    payload_digest_index_reference_matches,
    upsert_capture_payload_digest_index,
)
from webarchiver.db.models import CapturePayloadDigestIndex


def test_build_capture_payload_digest_index_values_uses_compact_payload_identity_without_url_or_path() -> None:
    capture = SimpleNamespace(
        id=7,
        url_id=99,
        artifact_id=12,
        finished_at=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        started_at=None,
        content_type_code=5,
    )
    artifact = SimpleNamespace(id=12, content_hash="a" * 64, size_bytes=1234, content_type_code=5)

    values = build_capture_payload_digest_index_values(capture, capture_kind="get", artifact=artifact)

    assert values == {
        "payload_digest": "sha256:" + "a" * 64,
        "digest_prefix": "a" * 16,
        "shard_id": int("a" * 16, 16) % 1024,
        "content_length": 1234,
        "content_length_bucket_bytes": 2048,
        "content_type_code": 5,
        "capture_kind": "get",
        "capture_id": 7,
        "artifact_id": 12,
        "captured_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
    }
    dumped = json.dumps(values, default=str)
    assert "https://" not in dumped
    assert "get-artifacts" not in dumped


def test_payload_digest_index_reference_matches_query_by_digest_length_and_time() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    CapturePayloadDigestIndex.__table__.create(engine)
    factory = sessionmaker(bind=engine, future=True)
    digest = "sha256:" + "a" * 64
    with factory() as db:
        db.add_all(
            [
                CapturePayloadDigestIndex(
                    payload_digest=digest,
                    digest_prefix="a" * 16,
                    shard_id=1,
                    content_length=1234,
                    content_length_bucket_bytes=2048,
                    content_type_code=12,
                    capture_kind="get",
                    capture_id=3,
                    artifact_id=55,
                    captured_at=datetime(2026, 5, 10, 8, 0, tzinfo=UTC),
                ),
                CapturePayloadDigestIndex(
                    payload_digest=digest,
                    digest_prefix="a" * 16,
                    shard_id=1,
                    content_length=1234,
                    content_length_bucket_bytes=2048,
                    content_type_code=12,
                    capture_kind="get",
                    capture_id=7,
                    artifact_id=99,
                    captured_at=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
                ),
                CapturePayloadDigestIndex(
                    payload_digest=digest,
                    digest_prefix="a" * 16,
                    shard_id=1,
                    content_length=1234,
                    content_length_bucket_bytes=2048,
                    content_type_code=12,
                    capture_kind="post",
                    capture_id=9,
                    artifact_id=101,
                    captured_at=datetime(2026, 5, 12, 8, 0, tzinfo=UTC),
                ),
            ]
        )
        db.commit()

        matches = payload_digest_index_reference_matches(
            db,
            payload_digest=digest,
            content_length=1234,
            capture_kind="get",
            capture_id=7,
            require_earlier_than=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            limit=5,
        )

    assert [match.as_reference() for match in matches] == [
        {
            "kind": "get",
            "id": 3,
            "artifact_id": 55,
            "payload_digest": digest,
            "content_length": 1234,
            "content_type_code": 12,
            "finished_at": "2026-05-10T08:00:00+00:00",
        }
    ]


def test_payload_digest_index_reference_matches_rejects_unbounded_limit() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    CapturePayloadDigestIndex.__table__.create(engine)
    factory = sessionmaker(bind=engine, future=True)

    with factory() as db, pytest.raises(ValueError, match="limit must be >= 1"):
        payload_digest_index_reference_matches(
            db,
            payload_digest="sha256:" + "a" * 64,
            content_length=1234,
            capture_kind="get",
            capture_id=7,
            require_earlier_than=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            limit=0,
        )


def test_payload_digest_index_reference_matches_rejects_negative_content_length() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    CapturePayloadDigestIndex.__table__.create(engine)
    factory = sessionmaker(bind=engine, future=True)

    with factory() as db, pytest.raises(ValueError, match="content_length must be >= 0"):
        payload_digest_index_reference_matches(
            db,
            payload_digest="sha256:" + "a" * 64,
            content_length=-1,
            capture_kind="get",
            capture_id=7,
            require_earlier_than=datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
            limit=5,
        )


def test_upsert_capture_payload_digest_index_rolls_back_only_nested_transaction_on_index_error() -> None:
    db = MagicMock()
    nested = MagicMock()
    db.begin_nested.return_value = nested

    with patch(
        "webarchiver.application.payload_digest_index._upsert_capture_payload_digest_index",
        side_effect=SQLAlchemyError("missing payload digest index table"),
    ):
        assert upsert_capture_payload_digest_index(db, capture_kind="get", capture_id=7) is None

    db.begin_nested.assert_called_once_with()
    nested.rollback.assert_called_once_with()
    nested.commit.assert_not_called()
    db.rollback.assert_not_called()
