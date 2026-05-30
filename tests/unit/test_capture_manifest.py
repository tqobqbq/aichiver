from __future__ import annotations

from datetime import UTC, datetime
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import sessionmaker
import pytest

from webarchiver.application.capture_manifest import build_capture_dependency_index, build_capture_export_package, build_capture_manifest, capture_payload_digest_index_key, capture_revisit_candidate_profile
from webarchiver.db.models import Artifact, GetCapture, PostCapture


def test_capture_revisit_candidate_profile_prefers_persisted_digest_index() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Artifact: _ModelQuery(one=artifact),
            (GetCapture, Artifact): _ModelQuery(rows=[]),
            (PostCapture, Artifact): _ModelQuery(rows=[]),
        }
    )
    indexed_reference = SimpleNamespace(
        as_reference=lambda: {
            "kind": "get",
            "id": 3,
            "artifact_id": 55,
            "payload_digest": "sha256:" + "a" * 64,
            "content_length": 1234,
            "content_type_code": 12,
            "finished_at": "2026-05-10T08:00:00+00:00",
        }
    )

    with patch(
        "webarchiver.application.capture_manifest.payload_digest_index_reference_matches",
        return_value=[indexed_reference],
    ) as mock_index:
        result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    mock_index.assert_called_once()
    assert result is not None
    assert result["status"] == "revisit_candidate"
    assert result["source"] == "capture_payload_digest_index"
    assert result["reference_captures"] == [indexed_reference.as_reference()]
    assert "persisted_payload_digest_index_metadata_only" in result["limitations"]


def test_capture_revisit_candidate_profile_rolls_back_and_falls_back_when_digest_index_unavailable() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        finished_at=reference_finished_at,
        final_url="https://example.com/reference",
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Artifact: _ModelQuery(one=artifact),
            (GetCapture, Artifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, Artifact): _ModelQuery(rows=[]),
        }
    )
    db.rollback = MagicMock()

    with patch(
        "webarchiver.application.capture_manifest.payload_digest_index_reference_matches",
        side_effect=SQLAlchemyError("index relation missing"),
    ):
        result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    db.rollback.assert_called_once_with()
    assert result is not None
    assert result["status"] == "revisit_candidate"
    assert result["source"] == "capture_response_artifact_digest"
    assert "payload_digest_index_unavailable" in result["limitations"]
    assert "artifact_table_scan_fallback" in result["limitations"]


def _query_returning(row):
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = row
    return query


def test_capture_payload_digest_index_key_compacts_digest_without_raw_url_or_payload() -> None:
    result = capture_payload_digest_index_key(
        payload_digest="SHA256:" + "a" * 64,
        content_length=65_537,
        content_type="Text/HTML; charset=utf-8",
        shard_count=1024,
    )

    assert result == {
        "profile": "capture-payload-digest-index-key-v1",
        "digest_algorithm": "sha256",
        "payload_digest": "sha256:" + "a" * 64,
        "digest_prefix": "aaaaaaaaaaaaaaaa",
        "shard_count": 1024,
        "shard_id": 682,
        "content_length": 65_537,
        "content_length_bucket_bytes": 131_072,
        "content_length_bucket": "128KiB",
        "content_type_bucket": "text/html",
        "index_key": "shard=0682|digest=aaaaaaaaaaaaaaaa|len=128KiB|type=text/html",
        "raw_url_persisted": False,
        "payload_persisted": False,
        "limitations": [
            "diagnostic_index_key_only",
            "not_runtime_lookup",
            "not_payload_integrity_verification",
            "not_access_control_decision",
        ],
    }

class _ModelQuery:
    def __init__(self, *, one=None, rows=None) -> None:
        self._one = one
        self._rows = list(rows or [])

    def filter(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def join(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def order_by(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def limit(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def one_or_none(self):
        return self._one

    def all(self):
        return self._rows


class _ModelDb:
    def __init__(self, mapping: dict[type, _ModelQuery]) -> None:
        self.mapping = mapping

    def query(self, *models: type) -> _ModelQuery:
        key = models[0] if len(models) == 1 else models
        query = self.mapping.get(key)
        if query is None:
            return _ModelQuery()
        return query


def _create_revisit_profile_sqlite_tables(connection) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE artifact_files (
                id INTEGER PRIMARY KEY,
                written_bytes INTEGER NOT NULL DEFAULT 0
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE artifacts (
                id INTEGER PRIMARY KEY,
                file_id INTEGER NOT NULL DEFAULT 1,
                offset INTEGER NOT NULL DEFAULT 0,
                size_bytes INTEGER NOT NULL,
                content_hash VARCHAR(64),
                created_at DATETIME,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE get_captures (
                id INTEGER PRIMARY KEY,
                url_id INTEGER,
                script_id INTEGER,
                artifact_id INTEGER,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                content_type_code INTEGER,
                final_url TEXT,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME,
                updated_at DATETIME,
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
                url_id INTEGER,
                script_id INTEGER,
                request_artifact_id INTEGER,
                response_artifact_id INTEGER,
                trigger_type VARCHAR(32),
                status VARCHAR(32),
                http_status INTEGER,
                request_content_type_code INTEGER,
                content_type_code INTEGER,
                final_url TEXT,
                started_at DATETIME,
                finished_at DATETIME,
                created_at DATETIME,
                updated_at DATETIME,
                deleted_at DATETIME,
                is_deleted BOOLEAN NOT NULL DEFAULT 0
            )
            """
        )
    )


def test_capture_revisit_candidate_profile_summarizes_digest_match_without_payload_or_url() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        finished_at=reference_finished_at,
        final_url="https://example.com/reference",
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Artifact: _ModelQuery(one=artifact),
            (GetCapture, Artifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, Artifact): _ModelQuery(rows=[]),
        }
    )

    result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    assert result == {
        "profile": "capture-payload-reuse-candidate-profile-v1",
        "source": "capture_response_artifact_digest",
        "status": "revisit_candidate",
        "capture": {
            "kind": "get",
            "id": 7,
            "artifact_id": 99,
            "payload_digest": "sha256:" + "a" * 64,
            "content_length": 1234,
            "content_type_code": 12,
            "finished_at": "2026-05-11T09:30:00+00:00",
        },
        "matching_payload_count": 1,
        "reference_captures": [
            {
                "kind": "get",
                "id": 3,
                "artifact_id": 55,
                "payload_digest": "sha256:" + "a" * 64,
                "content_length": 1234,
                "content_type_code": 12,
                "http_status": 200,
                "finished_at": "2026-05-10T08:00:00+00:00",
            }
        ],
        "payload_reuse_candidate": {
            "eligible": True,
            "payload_persisted": False,
            "refers_to_capture": {"kind": "get", "id": 3},
            "match_fields": ["payload_digest", "content_length"],
        },
        "limitations": [
            "digest_match_only",
            "not_payload_byte_compare",
            "not_runtime_deduplication_decision",
            "not_runtime_deduplication_store",
            "raw_url_not_returned",
            "payload_bytes_not_returned",
        ],
    }
    serialized = json.dumps(result)
    assert "https://example.com" not in serialized
    assert "storage_path" not in serialized


def test_capture_revisit_candidate_profile_ignores_later_digest_match() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    later_finished_at = datetime(2026, 5, 12, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        finished_at=finished_at,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    later_capture = SimpleNamespace(
        id=9,
        artifact_id=101,
        http_status=200,
        content_type_code=12,
        finished_at=later_finished_at,
        final_url="https://example.com/later",
        is_deleted=False,
    )
    later_artifact = SimpleNamespace(
        id=101,
        storage_path="get-artifacts/later.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Artifact: _ModelQuery(one=artifact),
            (GetCapture, Artifact): _ModelQuery(rows=[(capture, artifact), (later_capture, later_artifact)]),
            (PostCapture, Artifact): _ModelQuery(rows=[]),
        }
    )

    result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    assert result is not None
    assert result["status"] == "unique_payload"
    assert result["matching_payload_count"] == 0
    assert result["reference_captures"] == []
    assert result["payload_reuse_candidate"]["eligible"] is False


def test_capture_revisit_candidate_profile_requires_current_capture_time_for_reference() -> None:
    reference_finished_at = datetime(2026, 5, 10, 8, 0, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        artifact_id=99,
        http_status=200,
        content_type_code=12,
        started_at=None,
        finished_at=None,
        final_url="https://example.com/current",
        is_deleted=False,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/current.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    reference_capture = SimpleNamespace(
        id=3,
        artifact_id=55,
        http_status=200,
        content_type_code=12,
        finished_at=reference_finished_at,
        final_url="https://example.com/reference",
        is_deleted=False,
    )
    reference_artifact = SimpleNamespace(
        id=55,
        storage_path="get-artifacts/reference.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Artifact: _ModelQuery(one=artifact),
            (GetCapture, Artifact): _ModelQuery(rows=[(capture, artifact), (reference_capture, reference_artifact)]),
            (PostCapture, Artifact): _ModelQuery(rows=[]),
        }
    )

    result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)

    assert result is not None
    assert result["status"] == "unique_payload"
    assert result["matching_payload_count"] == 0
    assert result["payload_reuse_candidate"]["eligible"] is False


def test_capture_revisit_candidate_profile_rejects_boolean_limit() -> None:
    db = _ModelDb({})

    with pytest.raises(ValueError, match="limit must be >= 1"):
        capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=False)


def test_capture_revisit_candidate_profile_uses_real_sqlalchemy_join_and_earlier_filter() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    digest = "a" * 64
    with engine.begin() as connection:
        _create_revisit_profile_sqlite_tables(connection)
        connection.execute(
            text(
                """
                INSERT INTO artifact_files (id, written_bytes) VALUES (1, 0)
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO artifacts (id, file_id, offset, content_hash, size_bytes, is_deleted)
                VALUES
                    (55, 1, 0, :digest, 1234, 0),
                    (99, 1, 1234, :digest, 1234, 0),
                    (101, 1, 2468, :digest, 1234, 0)
                """
            ),
            {"digest": digest},
        )
        connection.execute(
            text(
                """
                INSERT INTO get_captures (
                    id, url_id, script_id, artifact_id, trigger_type, status, http_status, content_type_code,
                    final_url, finished_at, is_deleted
                )
                VALUES
                    (3, 4, 3, 55, 'seed', 'completed', 200, 12, 'https://example.com/earlier', :earlier_at, 0),
                    (7, 4, 3, 99, 'seed', 'completed', 200, 12, 'https://example.com/current', :current_at, 0),
                    (9, 4, 3, 101, 'seed', 'completed', 200, 12, 'https://example.com/later', :later_at, 0)
                """
            ),
            {
                "earlier_at": "2026-05-10 08:00:00",
                "current_at": "2026-05-11 09:30:00",
                "later_at": "2026-05-12 08:00:00",
            },
        )
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = capture_revisit_candidate_profile(db, capture_kind="get", capture_id=7, limit=5)
    finally:
        db.close()
        engine.dispose()

    assert result is not None
    assert result["status"] == "revisit_candidate"
    assert result["matching_payload_count"] == 1
    assert result["payload_reuse_candidate"]["eligible"] is True
    assert result["payload_reuse_candidate"]["refers_to_capture"] == {"kind": "get", "id": 3}
    assert [reference["id"] for reference in result["reference_captures"]] == [3]


def test_build_capture_manifest_returns_get_capture_evidence() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
        final_url="https://example.com/page",
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_manifest(db, capture_kind="get", capture_id=7)

    assert result == {
        "manifest_version": "2026-05-11.1",
        "capture": {
            "id": 7,
            "kind": "get",
            "url_id": 4,
            "original_url": "https://example.com/source",
            "final_url": "https://example.com/page",
            "script_id": 3,
            "trigger_type": "seed",
            "status": "completed",
            "http_status": 200,
            "content_type_code": 12,
            "content_type": "text/html; charset=utf-8",
            "started_at": None,
            "finished_at": "2026-05-11T09:30:00+00:00",
            "used_session_reuse": False,
        },
        "artifacts": [
            {
                "role": "response",
                "table": "artifacts",
                "id": 99,
                "storage_path": "get-artifacts/aa/page.html",
                "content_hash": "a" * 64,
                "size_bytes": 1234,
            }
        ],
        "replay": {
            "render_url": "/api/captures/get/7/render",
            "replay_ready": True,
            "missing_artifacts": [],
            "memento": {
                "status": "uri_m_headers_ready",
                "memento_url": "/api/replay/get/7/render",
                "timegate_url": "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage",
                "timemap_url": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
                "timemap_urls": {
                    "json": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage",
                    "link": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link",
                    "cdxj": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=cdxj",
                    "ndjson": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson",
                },
                "original_url": "https://example.com/page",
                "headers": {
                    "Memento-Datetime": "Mon, 11 May 2026 09:30:00 GMT",
                    "Link": (
                        '<https://example.com/page>; rel="original", '
                        '</api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timegate", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage>; rel="timemap"; type="application/json", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=link>; rel="timemap"; '
                        'type="application/link-format", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=cdxj>; rel="timemap"; '
                        'type="application/cdxj+plain", '
                        '</api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpage&format=ndjson>; rel="timemap"; '
                        'type="application/x-ndjson"'
                    ),
                },
                "missing": [],
            },
        },
        "replay_qa": {
            "qa_version": "2026-05-12.1",
            "status": "passed",
            "checks": {
                "response_artifact_present": True,
                "required_artifacts_present": True,
                "artifact_hashes_present": True,
                "artifact_sizes_present": True,
                "render_url_present": True,
                "capture_completed": True,
            },
            "failures": [],
        },
    }


def test_build_capture_manifest_includes_topic_relevance_metadata() -> None:
    from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, TopicFrontierState, Url

    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="frontier"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
        final_url="https://example.com/page",
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    frontier_state = SimpleNamespace(
        url_id=4,
        topic_score=82,
        uncertainty_score=18,
        priority_score=70,
        score_breakdown_json={
            "scorer_version": "topic-link-scorer-v2",
            "source": "topic_frontier_projection",
            "signals": {"anchor": 42},
        },
    )
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture),
            Url: _ModelQuery(one=url),
            Artifact: _ModelQuery(one=artifact),
            ContentTypeCode: _ModelQuery(one=content_type),
            TopicFrontierState: _ModelQuery(one=frontier_state),
        }
    )

    result = build_capture_manifest(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["capture"]["topic_relevance"] == {
        "topic_score": 82,
        "uncertainty_score": 18,
        "priority_score": 70,
        "scorer_version": "topic-link-scorer-v2",
        "source": "topic_frontier_projection",
        "score_breakdown": {
            "scorer_version": "topic-link-scorer-v2",
            "source": "topic_frontier_projection",
            "signals": {"anchor": 42},
        },
    }


def test_build_capture_export_package_wraps_manifest_with_file_inventory() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        response_headers_json={"Content-Type": "text/html; charset=utf-8", "X-Test": "ok"},
        final_url="https://example.com/page",
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["package_kind"] == "capture_export"
    assert result["package_version"] == "2026-05-12.2"
    assert result["entrypoints"] == {
        "manifest_url": "/api/captures/get/7/manifest",
        "render_url": "/api/captures/get/7/render",
    }
    assert result["replay_ready"] is True
    assert result["replay_qa"] == result["manifest"]["replay_qa"]
    assert result["manifest"]["capture"]["id"] == 7
    assert result["files"] == [
        {
            "role": "response",
            "table": "artifacts",
            "artifact_id": 99,
            "storage_path": "get-artifacts/aa/page.html",
            "content_hash": "a" * 64,
            "size_bytes": 1234,
        }
    ]
    assert "portable_formats" not in result


def test_build_capture_export_package_includes_response_dependency_index_for_html_artifact() -> None:
    from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/path/page.html",
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            Artifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><head><link href="/app.css"></head><body><img src="img/logo.png"></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["replay_interpretation"]["dependency_indexes"] == [
        {
            "artifact_role": "response",
            "artifact_table": "artifacts",
            "artifact_id": 99,
            "storage_path": "get-artifacts/aa/page.html",
            "index": {
                "dependency_index_version": "2026-05-16.1",
                "base_url": "https://example.com/path/page.html",
                "content_type": "text/html",
                "rewrite_decision": {
                    "mode": "html",
                    "should_rewrite": True,
                    "reason": "content_type_html",
                },
                "dependencies": [
                    {
                        "source": "html_attr:href",
                        "original": "/app.css",
                        "resolved_url": "https://example.com/app.css",
                    },
                    {
                        "source": "html_attr:src",
                        "original": "img/logo.png",
                        "resolved_url": "https://example.com/path/img/logo.png",
                    },
                ],
            },
        }
    ]
    storage.get_bytes.assert_called_once_with("get-artifacts/aa/page.html")


def test_build_capture_export_package_uses_content_type_code_before_storage_path_suffix() -> None:
    from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/path/page",
        started_at=None,
        finished_at=None,
        is_deleted=False,
        response_headers_json=None,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/opaque.bin",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html; charset=utf-8")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            Artifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><body><script src="/app.js"></script></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    index = result["replay_interpretation"]["dependency_indexes"][0]["index"]
    assert index["content_type"] == "text/html"
    assert index["rewrite_decision"]["mode"] == "html"
    assert index["dependencies"] == [
        {
            "source": "html_attr:src",
            "original": "/app.js",
            "resolved_url": "https://example.com/app.js",
        }
    ]


def test_build_capture_export_package_reports_missing_dependency_qa() -> None:
    from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=None,
        final_url="https://example.com/path/page.html",
        started_at=None,
        finished_at=None,
        is_deleted=False,
        response_headers_json=None,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(
                one=capture,
                rows=[
                    capture,
                    SimpleNamespace(final_url="https://example.com/app.css"),
                ],
            ),
            Url: _ModelQuery(one=url),
            Artifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><head><link href="/app.css"><script src="/missing.js"></script></head></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    dependency_qa = result["replay_interpretation"]["dependency_qa"]
    assert dependency_qa == {
        "status": "failed",
        "checked_dependency_count": 2,
        "archived_dependency_count": 1,
        "missing_dependency_count": 1,
        "missing_dependencies": [
            {
                "resolved_url": "https://example.com/missing.js",
                "source": "html_attr:src",
                "artifact_id": 99,
            }
        ],
        "missing_by_host": [{"host": "example.com", "count": 1}],
        "missing_by_source": [{"source": "html_attr:src", "count": 1}],
    }


def test_build_capture_dependency_index_returns_replay_interpretation_only() -> None:
    from webarchiver.db.models import ContentTypeCode, Artifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/path/page.html",
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            Artifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><body><img src="/logo.png"></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_dependency_index(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["capture"] == {
        "kind": "get",
        "id": 7,
        "final_url": "https://example.com/path/page.html",
    }
    assert result["dependency_indexes"][0]["artifact_id"] == 99
    assert result["dependency_indexes"][0]["index"]["dependencies"] == [
        {
            "source": "html_attr:src",
            "original": "/logo.png",
            "resolved_url": "https://example.com/logo.png",
        }
    ]
    assert result["dependency_qa"]["missing_dependency_count"] == 1
    assert "manifest" not in result
    assert "portable_formats" not in result


def test_build_capture_manifest_returns_post_request_and_response_artifacts() -> None:
    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=201,
        content_type_code=13,
        final_url="https://example.com/post",
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.json",
        content_hash="b" * 64,
        size_bytes=200,
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/response.html",
        content_hash="c" * 64,
        size_bytes=300,
        content_type_code=13,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=13, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(request_artifact),
        _query_returning(response_artifact),
        _query_returning(None),
        _query_returning(content_type),
        _query_returning(None),
    ]

    result = build_capture_manifest(db, capture_kind="post", capture_id=8)

    assert result["capture"]["used_session_reuse"] is True
    assert result["artifacts"] == [
        {
            "role": "request",
            "table": "artifacts",
            "id": 11,
            "storage_path": "post-artifacts/request.json",
            "content_hash": "b" * 64,
            "size_bytes": 200,
        },
        {
            "role": "response",
            "table": "artifacts",
            "id": 12,
            "storage_path": "get-artifacts/response.html",
            "content_hash": "c" * 64,
            "size_bytes": 300,
        },
    ]
    assert result["replay"] == {
        "render_url": "/api/captures/post/8/render",
        "replay_ready": True,
        "missing_artifacts": [],
        "memento": {
            "status": "uri_m_headers_not_available",
            "memento_url": "/api/replay/post/8/render",
            "timegate_url": "/api/replay/timegate?url=https%3A%2F%2Fexample.com%2Fpost",
            "timemap_url": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost",
            "timemap_urls": {
                "json": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost",
                "link": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost&format=link",
                "cdxj": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost&format=cdxj",
                "ndjson": "/api/replay/timemap?url=https%3A%2F%2Fexample.com%2Fpost&format=ndjson",
            },
            "original_url": "https://example.com/post",
            "missing": ["capture_datetime"],
        },
    }
    assert result["replay_qa"] == {
        "qa_version": "2026-05-12.1",
        "status": "passed",
        "checks": {
            "response_artifact_present": True,
            "required_artifacts_present": True,
            "artifact_hashes_present": True,
            "artifact_sizes_present": True,
            "render_url_present": True,
            "capture_completed": True,
        },
        "failures": [],
    }


def test_build_capture_manifest_marks_replay_qa_failed_for_incomplete_evidence() -> None:
    capture = SimpleNamespace(
        id=10,
        url_id=6,
        script_id=5,
        artifact_id=13,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="failed"),
        http_status=500,
        content_type_code=12,
        final_url="https://example.com/broken",
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=6, original_url="https://example.com/broken")
    artifact = SimpleNamespace(
        id=13,
        storage_path="get-artifacts/broken.html",
        content_hash=None,
        size_bytes=-1,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact), _query_returning(None)]

    result = build_capture_manifest(db, capture_kind="get", capture_id=10)

    assert result["replay"]["replay_ready"] is False
    assert result["replay_qa"] == {
        "qa_version": "2026-05-12.1",
        "status": "failed",
        "checks": {
            "response_artifact_present": True,
            "required_artifacts_present": True,
            "artifact_hashes_present": False,
            "artifact_sizes_present": False,
            "render_url_present": True,
            "capture_completed": False,
        },
        "failures": [
            "artifact_hashes_missing",
            "artifact_sizes_missing",
            "capture_not_completed",
        ],
    }
