import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import (
    CaptureSearchDocument,
    GeneratedSiteCrawlerPayload,
    GetArtifact,
    GetCapture,
    PostCapture,
    SearchIndexAlertNotification,
    SearchIndexWorkerFleetRecommendation,
    SearchIndexWorkerFleetTarget,
    SearchIndexWorkerLease,
    SearchIndexWorkItem,
    TopicFrontierState,
    Url,
)
from webarchiver.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR
from webarchiver.search.indexing import build_search_document


def test_build_search_document_joins_non_empty_parts() -> None:
    value = build_search_document("Title", None, "Body text")
    assert value == "Title\nBody text"


def test_build_capture_search_document_combines_indexed_fields() -> None:
    from webarchiver.search.indexing import build_capture_search_document

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    result = build_capture_search_document(
        capture_kind="get",
        capture_id=7,
        url_id=4,
        captured_at=captured_at,
        final_url="https://example.com/thread/1",
        original_url="https://example.com/source",
        http_status=200,
        fields={
            "status": "completed",
            "last_http_status": "503",
            "last_error_kind": "TimeoutError",
            "response_body": "needle phrase",
        },
    )

    assert result == {
        "capture_kind": "get",
        "capture_id": 7,
        "url_id": 4,
        "captured_at": captured_at,
        "final_url": "https://example.com/thread/1",
        "original_url": "https://example.com/source",
        "http_status": 200,
        "document": "\n".join(
            [
                "https://example.com/thread/1",
                "https://example.com/source",
                "200",
                "completed",
                "503",
                "TimeoutError",
                "needle phrase",
                "discussion",
                "0.4",
                "['url_discussion_token:/thread/']",
                "2026-05-18.1",
            ]
        ),
        "indexed_fields_json": {
            "final_url": "https://example.com/thread/1",
            "original_url": "https://example.com/source",
            "http_status": 200,
            "status": "completed",
            "last_http_status": "503",
            "last_error_kind": "TimeoutError",
            "response_body": "needle phrase",
            "page_type_classification": {
                "page_type": "discussion",
                "confidence": 0.4,
                "matched_signals": ["url_discussion_token:/thread/"],
                "classifier_version": "2026-05-18.1",
            },
        },
        "content_hash": None,
    }


def test_build_capture_search_document_bounds_stored_text_without_losing_vector_source() -> None:
    from webarchiver.search.indexing import build_capture_search_document

    long_body = "Lead paragraph. " + ("body filler " * 900) + "tailneedle"

    result = build_capture_search_document(
        capture_kind="get",
        capture_id=8,
        url_id=4,
        captured_at=datetime(2026, 5, 19, 8, 0, tzinfo=UTC),
        final_url="https://example.com/long",
        original_url="https://example.com/source",
        http_status=200,
        fields={"status": "completed", "response_body": long_body},
    )

    stored_body = result["indexed_fields_json"]["response_body"]
    assert isinstance(stored_body, str)
    assert len(stored_body) < len(long_body)
    assert "tailneedle" not in stored_body
    assert "tailneedle" not in result["document"]
    assert "tailneedle" in result["_search_vector_document"]
    assert result["indexed_fields_json"]["search_document_storage"] == {
        "profile": "tantivy-inspired-indexed-vs-stored-text-v1",
        "max_stored_text_chars": 8192,
        "stored_text_truncated": True,
        "indexed_but_not_fully_stored_fields": [
            {
                "field": "response_body",
                "original_chars": len(long_body),
                "stored_chars": 8192,
            }
        ],
    }


def test_upsert_capture_search_document_uses_unbounded_vector_source_for_truncated_documents(monkeypatch) -> None:
    from webarchiver.search import indexing as indexing_module

    long_body = "Lead paragraph. " + ("body filler " * 900) + "tailneedle"
    payload = indexing_module.build_capture_search_document(
        capture_kind="get",
        capture_id=8,
        url_id=4,
        captured_at=datetime(2026, 5, 19, 8, 0, tzinfo=UTC),
        final_url="https://example.com/long",
        original_url="https://example.com/source",
        http_status=200,
        fields={"status": "completed", "response_body": long_body},
    )
    monkeypatch.setattr(
        indexing_module,
        "build_search_vector_expression",
        lambda document_text: {"vector_source": document_text},
    )
    db = _FakeDb({CaptureSearchDocument: []})

    row = indexing_module._upsert_capture_search_document(db, payload)

    assert row.search_vector == {"vector_source": payload["_search_vector_document"]}
    assert "tailneedle" in row.search_vector["vector_source"]
    assert not hasattr(row, "_search_vector_document")


class _FakeQuery:
    def __init__(self, rows: list[object], one: object | None = None) -> None:
        self._rows = rows
        self._one = one

    def filter(self, *args: object) -> "_FakeQuery":
        return self

    def order_by(self, *args: object) -> "_FakeQuery":
        return self

    def outerjoin(self, *args: object) -> "_FakeQuery":
        return self

    def limit(self, value: int) -> "_FakeQuery":
        return self

    def with_for_update(self, **kwargs: object) -> "_FakeQuery":
        return self

    def all(self) -> list[object]:
        return self._rows

    def one_or_none(self) -> object | None:
        return self._one


class _FakeDb:
    def __init__(self, rows_by_model: dict[type, list[object]]) -> None:
        self._rows_by_model = rows_by_model
        self.added: list[object] = []
        self.flushed = False

    def query(self, model: type) -> _FakeQuery:
        if model is CaptureSearchDocument:
            return _FakeQuery([], one=None)
        rows = self._rows_by_model.get(model, [])
        return _FakeQuery(rows, one=rows[0] if rows else None)

    def add(self, row: object) -> None:
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True


class _FakeStorage:
    def __init__(self, payloads_by_key: dict[str, bytes]) -> None:
        self.payloads_by_key = payloads_by_key

    def get_bytes(self, key: str) -> bytes:
        return self.payloads_by_key[key]


def test_enqueue_capture_search_index_work_item_writes_compact_queue_row() -> None:
    from webarchiver.search.indexing import enqueue_capture_search_index_work_item

    db = _FakeDb({SearchIndexWorkItem: []})
    result = enqueue_capture_search_index_work_item(
        db,
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
    )

    assert result["profile"] == "search-index-work-queue-enqueue-v1"
    assert result["enqueue_result"] == "enqueued"
    assert result["enqueued_work_item_count"] == 1
    assert "durable_incremental_search_index_queue" in result["limitations"]
    row = db.added[0]
    assert isinstance(row, SearchIndexWorkItem)
    assert row.queue_key.startswith("search-index:")
    assert row.capture_kind == "get"
    assert row.capture_id == 7
    assert row.status == "pending"
    assert row.work_item_json["raw_url_persisted"] is False
    assert row.work_item_json["payload_bytes_persisted"] is False
    assert db.flushed is True


def test_claim_next_search_index_work_item_claims_pending_row_and_returns_token_once() -> None:
    from webarchiver.search.indexing import claim_next_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "search-index-work-item-v1"},
    )
    db = _FakeDb({SearchIndexWorkItem: [work_item]})

    result = claim_next_search_index_work_item(
        db,
        worker_id=" search-index-worker-a ",
        visibility_timeout_seconds=120,
        now=now,
    )

    claim_token = result["claim_token"]
    assert isinstance(claim_token, str)
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    assert result["profile"] == "search-index-work-item-claim-next-v1"
    assert result["claim_next_result"] == "claimed"
    assert result["claimed_work_item_count"] == 1
    assert result["claim_token_returned_once"] is True
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["work_item"]["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["execution_policy"]["claim_token_returned_once"] is True
    assert "claim_token_returned_once" in result["limitations"]
    assert "claim_token_hash_only_persisted" in result["limitations"]
    assert work_item.status == "claimed"
    assert work_item.claimed_by == "search-index-worker-a"
    assert work_item.lease_expires_at.isoformat() == "2026-05-24T12:02:00+00:00"
    assert work_item.attempt_count == 1
    assert work_item.work_item_json["claim"]["claim_token_hash"] == claim_token_hash
    assert work_item.work_item_json["claim"]["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert work_item.work_item_json["claim"]["raw_claim_token_persisted"] is False
    assert "claim_token" not in work_item.work_item_json["claim"]
    assert db.flushed is True


def test_claim_next_search_index_work_item_returns_idle_without_mutation() -> None:
    from webarchiver.search.indexing import claim_next_search_index_work_item

    db = _FakeDb({SearchIndexWorkItem: []})
    result = claim_next_search_index_work_item(
        db,
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=120,
        now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
    )

    assert result["profile"] == "search-index-work-item-claim-next-v1"
    assert result["claim_next_result"] == "no_pending_work_item"
    assert result["claimed_work_item_count"] == 0
    assert result["claim_token"] is None
    assert db.flushed is False


def test_process_next_search_index_work_item_indexes_capture_and_completes_queue_row() -> None:
    from webarchiver.search.indexing import process_next_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "search-index-work-item-v1"},
    )
    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/thread/1",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source", last_http_status=None, last_error_kind=None)
    artifact = SimpleNamespace(id=99, storage_path="get-artifacts/99.html", content_hash="a" * 64)
    db = _FakeDb(
        {
            SearchIndexWorkItem: [work_item],
            GetCapture: [get_capture],
            Url: [url],
            TopicFrontierState: [],
            GetArtifact: [artifact],
            CaptureSearchDocument: [],
        }
    )
    storage = _FakeStorage({"get-artifacts/99.html": b"<html>queued needle phrase</html>"})

    result = process_next_search_index_work_item(
        db,
        storage=storage,
        worker_id=" search-index-worker-a ",
        visibility_timeout_seconds=120,
        retry_delay_seconds=60,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-consumer-run-v1"
    assert result["queue_consumer_result"] == "completed"
    assert result["indexed_count"] == 1
    assert result["claim_token_hash_prefix"]
    assert result["heartbeat"]["worker_stage"] == "indexing_document"
    assert result["heartbeat"]["claim_token_hash_prefix"] == result["claim_token_hash_prefix"]
    assert result["execution_policy"]["durable_queue_consumer"] is True
    assert result["execution_policy"]["claim_token_hash_write"] is True
    assert "durable_incremental_search_index_queue" in result["limitations"]
    assert "claim_token_hash_only_persisted" in result["limitations"]
    assert work_item.status == "completed"
    assert work_item.claimed_by is None
    assert work_item.lease_expires_at is None
    assert work_item.attempt_count == 1
    assert work_item.last_result_status == "indexed"
    assert work_item.work_item_json["last_heartbeat"]["worker_id"] == "search-index-worker-a"
    assert work_item.work_item_json["last_claim"]["claim_token_hash_prefix"] == result["claim_token_hash_prefix"]
    assert "claim_token_hash" not in work_item.work_item_json["last_claim"]
    assert "claim" not in work_item.work_item_json
    assert len(db.added) == 1
    indexed = db.added[0]
    assert isinstance(indexed, CaptureSearchDocument)
    assert "queued needle phrase" in indexed.document


def test_process_claimed_search_index_work_item_indexes_capture_with_token_guard() -> None:
    from webarchiver.search.indexing import process_claimed_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    claim_token = "search-claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="search-index-worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "profile": "search-index-work-item-v1",
            "claim": {
                "profile": "search-index-work-item-claim-metadata-v1",
                "worker_id": "search-index-worker-a",
                "claimed_at": now.isoformat(),
                "lease_expires_at": "2026-05-24T12:05:00+00:00",
                "claim_token_hash": claim_token_hash,
                "claim_token_hash_prefix": claim_token_hash[:16],
            },
        },
    )
    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/thread/1",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source", last_http_status=None, last_error_kind=None)
    artifact = SimpleNamespace(id=99, storage_path="get-artifacts/99.html", content_hash="a" * 64)
    db = _FakeDb(
        {
            SearchIndexWorkItem: [work_item],
            GetCapture: [get_capture],
            Url: [url],
            TopicFrontierState: [],
            GetArtifact: [artifact],
            CaptureSearchDocument: [],
        }
    )
    storage = _FakeStorage({"get-artifacts/99.html": b"<html>claimed worker phrase</html>"})

    result = process_claimed_search_index_work_item(
        db,
        storage=storage,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token=claim_token,
        retry_delay_seconds=60,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-process-claimed-v1"
    assert result["process_result"] == "completed"
    assert result["indexed_count"] == 1
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["heartbeat"]["worker_stage"] == "indexing_document"
    assert result["execution_policy"]["claim_token_hash_only_verified"] is True
    assert "claim_token_required" in result["limitations"]
    assert work_item.status == "completed"
    assert work_item.claimed_by is None
    assert work_item.lease_expires_at is None
    assert work_item.last_result_status == "indexed"
    assert work_item.work_item_json["last_claim"]["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert "claim" not in work_item.work_item_json
    assert len(db.added) == 1
    indexed = db.added[0]
    assert isinstance(indexed, CaptureSearchDocument)
    assert "claimed worker phrase" in indexed.document


def test_process_claimed_search_index_work_item_rejects_wrong_token_without_mutation() -> None:
    from webarchiver.search.indexing import process_claimed_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    claim_token_hash = hashlib.sha256("search-claim-token-1".encode("utf-8")).hexdigest()
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="search-index-worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "profile": "search-index-work-item-v1",
            "claim": {
                "claim_token_hash": claim_token_hash,
                "claim_token_hash_prefix": claim_token_hash[:16],
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [work_item]})

    result = process_claimed_search_index_work_item(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="wrong-token",
        now=now,
    )

    assert result["process_result"] == "claim_token_mismatch"
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert work_item.status == "claimed"
    assert "last_heartbeat" not in work_item.work_item_json
    assert db.flushed is False


def test_process_next_search_index_work_item_indexes_generated_site_payload() -> None:
    from webarchiver.search.indexing import process_next_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:site-payload",
        capture_kind="site_payload",
        capture_id=81,
        source="coverage_repair_sweeper",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "search-index-work-item-v1"},
    )
    payload = SimpleNamespace(
        id=81,
        source_capture_kind=None,
        source_capture_id=None,
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/payload.json",
        payload_digest="sha256:" + ("c" * 64),
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        near_duplicate_decision=None,
        schema_version=None,
        selector_version=None,
        provenance_json=None,
        created_at=now,
    )
    db = _FakeDb(
        {
            SearchIndexWorkItem: [work_item],
            GeneratedSiteCrawlerPayload: [payload],
            CaptureSearchDocument: [],
        }
    )
    storage = _FakeStorage(
        {"generated-site-crawler-payloads/crawler-41/aa/payload.json": b'{"summary":"queued useful payload needle"}'}
    )

    result = process_next_search_index_work_item(
        db,
        storage=storage,
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=120,
        retry_delay_seconds=60,
        now=now,
    )

    assert result["queue_consumer_result"] == "completed"
    assert result["indexed_count"] == 1
    assert work_item.status == "completed"
    indexed = db.added[0]
    assert isinstance(indexed, CaptureSearchDocument)
    assert indexed.capture_kind == "site_payload"
    assert indexed.capture_id == 81
    assert "queued useful payload needle" in indexed.document
    assert indexed.content_hash == "c" * 64


def test_process_next_search_index_work_item_retries_failed_capture_index() -> None:
    from webarchiver.search.indexing import process_next_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={"profile": "search-index-work-item-v1"},
    )
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/thread/1",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=now,
        is_deleted=False,
    )
    artifact = SimpleNamespace(id=99, storage_path="get-artifacts/missing.html", content_hash="a" * 64)
    db = _FakeDb(
        {
            SearchIndexWorkItem: [work_item],
            GetCapture: [get_capture],
            Url: [],
            TopicFrontierState: [],
            GetArtifact: [artifact],
            CaptureSearchDocument: [],
        }
    )

    result = process_next_search_index_work_item(
        db,
        storage=_FakeStorage({}),
        worker_id="search-index-worker-a",
        retry_delay_seconds=60,
        now=now,
    )

    assert result["queue_consumer_result"] == "retry"
    assert result["indexed_count"] == 0
    assert result["error_kind"] == "KeyError"
    assert work_item.status == "pending"
    assert work_item.next_attempt_at.isoformat() == "2026-05-24T12:01:00+00:00"
    assert work_item.last_result_status == "index_error"
    assert work_item.last_error_kind == "KeyError"
    assert work_item.work_item_json["last_heartbeat"]["worker_stage"] == "indexing_document"


def test_heartbeat_search_index_work_item_records_progress_without_payload_values() -> None:
    from webarchiver.search.indexing import heartbeat_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    claim_token = "search-claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="search-index-worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "profile": "search-index-work-item-v1",
            "claim": {
                "profile": "search-index-work-item-claim-metadata-v1",
                "worker_id": "search-index-worker-a",
                "claim_token_hash": claim_token_hash,
                "claim_token_hash_prefix": claim_token_hash[:16],
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [work_item]})

    result = heartbeat_search_index_work_item(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token=claim_token,
        worker_stage="reading_payload",
        now=now,
    )

    assert result["profile"] == "search-index-work-item-heartbeat-v1"
    assert result["heartbeat_result"] == "recorded"
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["execution_policy"]["heartbeat_only"] is True
    assert result["execution_policy"]["claim_token_required"] is True
    assert result["execution_policy"]["claim_token_hash_only_verified"] is True
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert work_item.work_item_json["last_heartbeat"]["worker_stage"] == "reading_payload"
    assert work_item.work_item_json["last_heartbeat"]["heartbeat_at"] == "2026-05-24T12:00:00+00:00"
    assert work_item.work_item_json["last_heartbeat"]["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert db.flushed is True
    assert "claim_token_required" in result["limitations"]
    assert "claim_token_hash_only_verified" in result["limitations"]
    assert "payload_bytes_not_returned" in result["limitations"]


def test_heartbeat_search_index_work_item_rejects_wrong_worker_without_mutation() -> None:
    from webarchiver.search.indexing import heartbeat_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    claim_token = "search-claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="search-index-worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "profile": "search-index-work-item-v1",
            "claim": {
                "profile": "search-index-work-item-claim-metadata-v1",
                "worker_id": "search-index-worker-a",
                "claim_token_hash": claim_token_hash,
                "claim_token_hash_prefix": claim_token_hash[:16],
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [work_item]})

    result = heartbeat_search_index_work_item(
        db,
        work_item_id=5,
        worker_id="other-worker",
        claim_token=claim_token,
        worker_stage="reading_payload",
        now=now,
    )

    assert result["heartbeat_result"] == "worker_mismatch"
    assert "last_heartbeat" not in work_item.work_item_json


def test_heartbeat_search_index_work_item_rejects_wrong_claim_token_without_mutation() -> None:
    from webarchiver.search.indexing import heartbeat_search_index_work_item

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    claim_token_hash = hashlib.sha256("search-claim-token-1".encode("utf-8")).hexdigest()
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="search-index-worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "profile": "search-index-work-item-v1",
            "claim": {
                "profile": "search-index-work-item-claim-metadata-v1",
                "worker_id": "search-index-worker-a",
                "claim_token_hash": claim_token_hash,
                "claim_token_hash_prefix": claim_token_hash[:16],
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [work_item]})

    result = heartbeat_search_index_work_item(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="wrong-token",
        worker_stage="reading_payload",
        now=now,
    )

    assert result["heartbeat_result"] == "claim_token_mismatch"
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert "last_heartbeat" not in work_item.work_item_json


def test_renew_search_index_work_item_claim_extends_lease_with_token_guard() -> None:
    from webarchiver.search.indexing import renew_search_index_work_item_claim

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    claim_token = "search-claim-token-1"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    work_item = SimpleNamespace(
        id=5,
        queue_key="search-index:abc",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=now,
        claimed_by="search-index-worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "profile": "search-index-work-item-v1",
            "claim": {
                "profile": "search-index-work-item-claim-metadata-v1",
                "worker_id": "search-index-worker-a",
                "claimed_at": now.isoformat(),
                "lease_expires_at": "2026-05-24T12:01:00+00:00",
                "claim_token_hash": claim_token_hash,
                "claim_token_hash_prefix": claim_token_hash[:16],
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [work_item]})

    result = renew_search_index_work_item_claim(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token=claim_token,
        visibility_timeout_seconds=300,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-claim-renewal-v1"
    assert result["renewal_result"] == "renewed"
    assert result["lease_expires_at"] == "2026-05-24T12:05:00+00:00"
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert result["execution_policy"]["lease_renewal"] is True
    assert "renewal_only" in result["limitations"]
    assert work_item.lease_expires_at.isoformat() == "2026-05-24T12:05:00+00:00"
    assert work_item.work_item_json["claim"]["lease_expires_at"] == "2026-05-24T12:05:00+00:00"
    assert work_item.work_item_json["last_renewal"]["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert "claim_token" not in work_item.work_item_json["claim"]
    assert db.flushed is True


def test_search_index_work_queue_lag_profile_summarizes_bounded_queue_without_raw_values() -> None:
    from webarchiver.search.indexing import search_index_work_queue_lag_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:due",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
    )
    pending_retry = SimpleNamespace(
        id=2,
        queue_key="search-index:retry",
        capture_kind="post",
        capture_id=8,
        source="consumer_retry",
        status="pending",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        lease_expires_at=None,
        last_result_status="index_error",
        last_error_kind="TimeoutError",
    )
    claimed_expired = SimpleNamespace(
        id=3,
        queue_key="search-index:claimed",
        capture_kind="get",
        capture_id=9,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 0, tzinfo=UTC),
        lease_expires_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
    )
    completed = SimpleNamespace(
        id=4,
        queue_key="search-index:done",
        capture_kind="get",
        capture_id=10,
        source="capture_committed",
        status="completed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=None,
        lease_expires_at=None,
        last_result_status="indexed",
        last_error_kind=None,
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due, pending_retry, claimed_expired, completed]})

    result = search_index_work_queue_lag_profile(db, limit=3, now=now)

    assert result["profile"] == "search-index-work-queue-lag-profile-v1"
    assert result["sample_coverage"] == {
        "limit": 3,
        "sampled_work_item_count": 3,
        "work_item_sample_truncated": True,
    }
    assert result["queue_status_counts"] == {"pending": 2, "claimed": 1}
    assert result["result_status_counts"] == {"index_error": 1}
    assert result["error_kind_counts"] == {"TimeoutError": 1}
    assert result["lag_summary"] == {
        "pending_due_count": 1,
        "pending_delayed_count": 1,
        "retry_pending_count": 1,
        "claimed_active_count": 0,
        "claimed_expired_count": 1,
        "oldest_due_age_seconds": 300,
        "oldest_expired_lease_age_seconds": 60,
    }
    first_profile = result["work_item_profiles"][0]
    assert first_profile["queue_key_hash_prefix"]
    assert first_profile["due_lag_seconds"] == 300
    assert first_profile["raw_url_returned"] is False
    assert first_profile["payload_bytes_returned"] is False
    assert first_profile["artifact_path_returned"] is False
    assert "bounded_search_index_work_queue_lag_profile" in result["limitations"]


def test_search_index_work_queue_alert_profile_derives_low_cardinality_alerts_without_raw_values() -> None:
    from webarchiver.search.indexing import search_index_work_queue_alert_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    rows = [
        SimpleNamespace(
            id=1,
            queue_key="search-index:due",
            capture_kind="get",
            capture_id=7,
            source="capture_committed",
            status="pending",
            attempt_count=0,
            max_attempts=3,
            next_attempt_at=datetime(2026, 5, 24, 11, 0, tzinfo=UTC),
            lease_expires_at=None,
            last_result_status=None,
            last_error_kind=None,
        ),
        SimpleNamespace(
            id=2,
            queue_key="search-index:retry",
            capture_kind="post",
            capture_id=8,
            source="consumer_retry",
            status="pending",
            attempt_count=1,
            max_attempts=3,
            next_attempt_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
            lease_expires_at=None,
            last_result_status="index_error",
            last_error_kind="TimeoutError",
        ),
        SimpleNamespace(
            id=3,
            queue_key="search-index:claimed",
            capture_kind="get",
            capture_id=9,
            source="capture_committed",
            status="claimed",
            attempt_count=1,
            max_attempts=3,
            next_attempt_at=datetime(2026, 5, 24, 11, 0, tzinfo=UTC),
            lease_expires_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
            last_result_status=None,
            last_error_kind=None,
        ),
    ]
    db = _FakeDb({SearchIndexWorkItem: rows})

    result = search_index_work_queue_alert_profile(
        db,
        limit=10,
        pending_due_warning_threshold=1,
        pending_due_critical_threshold=5,
        oldest_due_age_warning_seconds=300,
        oldest_due_age_critical_seconds=1800,
        retry_pending_warning_threshold=1,
        retry_pending_critical_threshold=5,
        claimed_expired_warning_threshold=1,
        claimed_expired_critical_threshold=5,
        now=now,
    )

    assert result["profile"] == "search-index-work-queue-alert-profile-v1"
    assert result["alert_status"] == "critical"
    assert result["alert_counts"] == {"ok": 0, "warning": 3, "critical": 1}
    alerts = {alert["alert_name"]: alert for alert in result["alerts"]}
    assert alerts["pending_due_work_items"]["severity"] == "warning"
    assert alerts["pending_due_work_items"]["observed_value"] == 2
    assert alerts["oldest_due_age_seconds"]["severity"] == "critical"
    assert alerts["oldest_due_age_seconds"]["observed_value"] == 3600
    assert result["execution_policy"]["queue_mutation"] is False
    assert result["execution_policy"]["payload_bytes_read"] is False
    assert "bounded_search_index_work_queue_alert_profile" in result["limitations"]
    assert "raw_urls_not_returned" in result["limitations"]
    assert "payload_bytes_not_returned" in result["limitations"]
    assert "artifact_paths_not_returned" in result["limitations"]


def test_search_index_work_item_liveness_profile_summarizes_claimed_workers_without_payload_values() -> None:
    from webarchiver.search.indexing import search_index_work_item_liveness_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    active = SimpleNamespace(
        id=1,
        queue_key="search-index:active",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        claimed_by="worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 10, tzinfo=UTC),
        work_item_json={
            "claim": {
                "claim_token_hash": "a" * 64,
                "claim_token_hash_prefix": "a" * 16,
            },
            "last_heartbeat": {
                "heartbeat_at": "2026-05-24T11:59:30+00:00",
                "worker_id": "worker-a",
                "worker_stage": "reading_payload",
            }
        },
    )
    expiring = SimpleNamespace(
        id=2,
        queue_key="search-index:expiring",
        capture_kind="site_payload",
        capture_id=8,
        source="capture_committed",
        status="claimed",
        attempt_count=2,
        max_attempts=3,
        claimed_by="worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 0, 30, tzinfo=UTC),
        work_item_json={
            "claim": {
                "claim_token_hash": "b" * 64,
                "claim_token_hash_prefix": "b" * 16,
            },
            "last_heartbeat": {
                "heartbeat_at": "2026-05-24T11:56:00+00:00",
                "worker_id": "worker-a",
                "worker_stage": "writing_index",
            }
        },
    )
    expired = SimpleNamespace(
        id=3,
        queue_key="search-index:expired",
        capture_kind="post",
        capture_id=9,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        claimed_by="worker-b",
        lease_expires_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
        work_item_json={},
    )
    pending = SimpleNamespace(
        id=4,
        queue_key="search-index:pending",
        capture_kind="get",
        capture_id=10,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        claimed_by=None,
        lease_expires_at=None,
        work_item_json={},
    )
    db = _FakeDb({SearchIndexWorkItem: [active, expiring, expired, pending]})

    result = search_index_work_item_liveness_profile(
        db,
        limit=10,
        expiring_soon_seconds=60,
        heartbeat_stale_after_seconds=120,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-liveness-profile-v1"
    assert result["sample_coverage"] == {
        "limit": 10,
        "claimed_work_item_sampled_count": 3,
        "claimed_work_item_sample_truncated": False,
    }
    assert result["liveness_summary"] == {
        "claimed_work_item_count": 3,
        "worker_count": 2,
        "active_lease_count": 2,
        "expiring_soon_lease_count": 1,
        "expired_lease_count": 1,
        "missing_lease_count": 0,
        "oldest_expired_lease_age_seconds": 120,
        "soonest_lease_seconds": 30,
        "expiring_soon_seconds": 60,
        "active_heartbeat_count": 1,
        "stale_heartbeat_count": 1,
        "missing_heartbeat_count": 1,
        "heartbeat_stale_after_seconds": 120,
        "latest_heartbeat_at": "2026-05-24T11:59:30+00:00",
        "claim_token_guarded_count": 2,
        "missing_claim_token_count": 1,
    }
    assert result["lease_status_counts"] == {"active": 1, "expiring_soon": 1, "expired": 1}
    assert result["heartbeat_status_counts"] == {
        "active_heartbeat": 1,
        "stale_heartbeat": 1,
        "missing_heartbeat": 1,
    }
    assert result["heartbeat_stage_counts"] == {"reading_payload": 1, "writing_index": 1}
    worker_profiles = {profile["worker_id"]: profile for profile in result["worker_profiles"]}
    assert worker_profiles["worker-a"]["claimed_work_item_count"] == 2
    assert worker_profiles["worker-a"]["claim_token_guarded_count"] == 2
    assert worker_profiles["worker-a"]["capture_kind_counts"] == {"get": 1, "site_payload": 1}
    assert worker_profiles["worker-a"]["heartbeat_stage_counts"] == {"reading_payload": 1, "writing_index": 1}
    assert worker_profiles["worker-b"]["expired_lease_count"] == 1
    first_profile = result["work_item_profiles"][0]
    assert first_profile["queue_key_hash_prefix"]
    assert first_profile["heartbeat_status"] == "active_heartbeat"
    assert first_profile["worker_stage"] == "reading_payload"
    assert first_profile["claim_token_status"] == "claim_token_guarded"
    assert first_profile["claim_token_hash_prefix"] == "a" * 16
    assert first_profile["raw_url_returned"] is False
    assert first_profile["payload_bytes_returned"] is False
    assert first_profile["artifact_path_returned"] is False
    assert result["execution_policy"]["heartbeat_metadata_only"] is True
    assert result["execution_policy"]["queue_mutation"] is False
    assert "metadata_only_liveness_profile" in result["limitations"]
    assert "heartbeat_metadata_only" in result["limitations"]
    assert "not_worker_process_probe" in result["limitations"]


def test_search_index_work_item_worker_fleet_profile_recommends_workers_without_raw_worker_ids() -> None:
    from webarchiver.search.indexing import search_index_work_item_worker_fleet_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending-due",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        work_item_json={},
    )
    active = SimpleNamespace(
        id=2,
        queue_key="search-index:active",
        capture_kind="get",
        capture_id=8,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
        claimed_by="search-index-worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 10, tzinfo=UTC),
        work_item_json={
            "claim": {
                "claim_token_hash": "a" * 64,
                "claim_token_hash_prefix": "a" * 16,
            },
            "last_heartbeat": {
                "heartbeat_at": "2026-05-24T11:59:30+00:00",
                "worker_id": "search-index-worker-a",
                "worker_stage": "writing_index",
            },
        },
    )
    expired = SimpleNamespace(
        id=3,
        queue_key="search-index:expired",
        capture_kind="site_payload",
        capture_id=9,
        source="capture_committed",
        status="claimed",
        attempt_count=2,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 45, tzinfo=UTC),
        claimed_by="search-index-worker-b",
        lease_expires_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
        work_item_json={},
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due, active, expired]})

    result = search_index_work_item_worker_fleet_profile(
        db,
        limit=10,
        expiring_soon_seconds=60,
        heartbeat_stale_after_seconds=120,
        target_ready_backlog_per_worker=2,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-worker-fleet-profile-v1"
    assert result["readiness_status"] == "warning"
    assert result["fleet_summary"]["ready_backlog_count"] == 2
    assert result["fleet_summary"]["observed_workload_count"] == 3
    assert result["fleet_summary"]["healthy_worker_count"] == 1
    assert result["fleet_summary"]["degraded_worker_count"] == 1
    assert result["fleet_summary"]["recommended_worker_count"] == 2
    assert result["fleet_summary"]["worker_gap_count"] == 1
    assert result["scaling_recommendation"]["recommended_action"] == "scale_search_index_work_item_workers"
    assert result["execution_policy"]["worker_ids_returned"] is False
    assert result["execution_policy"]["worker_ids_hash_only_returned"] is True
    assert "raw_worker_ids_not_returned" in result["limitations"]
    assert "metadata_only_worker_fleet_profile" in result["limitations"]
    worker_sample = result["worker_samples"][0]
    assert worker_sample["worker_id_hash_prefix"]
    assert worker_sample["raw_worker_id_returned"] is False
    serialized = json.dumps(result, sort_keys=True)
    assert "search-index-worker-a" not in serialized
    assert "search-index-worker-b" not in serialized


def test_search_index_work_item_worker_fleet_profile_counts_idle_worker_leases() -> None:
    from webarchiver.search.indexing import search_index_work_item_worker_fleet_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending-due",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        work_item_json={},
    )
    idle_worker_lease = SimpleNamespace(
        id=1,
        worker_id="search-index-worker-idle",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-idle").hexdigest()[:16],
        worker_group="default",
        lease_generation=3,
        status="active",
        renewed_at=datetime(2026, 5, 24, 11, 59, 50, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        heartbeat_interval_seconds=10,
        transition_count=2,
    )
    db = _FakeDb(
        {
            SearchIndexWorkItem: [pending_due],
            SearchIndexWorkerLease: [idle_worker_lease],
        }
    )

    result = search_index_work_item_worker_fleet_profile(
        db,
        limit=10,
        target_ready_backlog_per_worker=1,
        now=now,
    )

    assert result["readiness_status"] == "ok"
    assert result["fleet_summary"]["ready_backlog_count"] == 1
    assert result["fleet_summary"]["observed_worker_count"] == 1
    assert result["fleet_summary"]["healthy_worker_count"] == 1
    assert result["fleet_summary"]["worker_gap_count"] == 0
    assert result["fleet_summary"]["worker_lease_observed_worker_count"] == 1
    assert result["fleet_summary"]["worker_lease_active_worker_count"] == 1
    assert result["worker_lease_liveness_counts"] == {"active": 1}
    assert result["execution_policy"]["derived_from_worker_lease_liveness_profile"] is True
    assert "derived_from_search_index_worker_lease_liveness_profile" in result["limitations"]
    assert "search_index_worker_lease_liveness_only" in result["limitations"]
    worker_sample = result["worker_samples"][0]
    assert worker_sample["worker_state"] == "healthy"
    assert worker_sample["claimed_work_item_count"] == 0
    assert worker_sample["worker_lease_profile_observed"] is True
    assert worker_sample["worker_lease_liveness"] == "active"
    assert worker_sample["worker_lease_generation"] == 3
    assert "search_index_worker_lease_liveness_profile" in worker_sample["worker_observation_sources"]
    serialized = json.dumps(result, sort_keys=True)
    assert "search-index-worker-idle" not in serialized


def test_record_search_index_work_item_worker_fleet_recommendation_writes_compact_ledger() -> None:
    from webarchiver.search.indexing import record_search_index_work_item_worker_fleet_recommendation

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending-due",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        work_item_json={},
    )
    db = _FakeDb(
        {
            SearchIndexWorkItem: [pending_due],
            SearchIndexWorkerLease: [],
            SearchIndexWorkerFleetRecommendation: [],
        }
    )

    result = record_search_index_work_item_worker_fleet_recommendation(
        db,
        worker_group="primary",
        limit=10,
        target_ready_backlog_per_worker=1,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-worker-fleet-recommendation-record-v1"
    assert result["recommendation_result"] == "recorded"
    assert result["recorded_recommendation_count"] == 1
    assert result["worker_group"] == "primary"
    assert result["readiness_status"] == "critical"
    assert result["recommended_action"] == "start_search_index_work_item_workers"
    assert result["recommended_worker_count"] == 1
    assert result["execution_policy"]["recommendation_ledger_write"] is True
    assert result["execution_policy"]["external_autoscaler_invoked"] is False
    assert "durable_recommendation_only" in result["limitations"]
    assert "not_autoscaler" in result["limitations"]
    assert len(db.added) == 1
    row = db.added[0]
    assert row.worker_group == "primary"
    assert row.recommended_action == "start_search_index_work_item_workers"
    assert row.recommended_worker_count == 1
    assert row.ready_backlog_count == 1
    assert row.recommendation_json["profile"] == "search-index-worker-fleet-recommendation-compact-v1"
    assert row.recommendation_json["raw_worker_ids_persisted"] is False
    assert db.flushed is True


def test_record_search_index_work_item_worker_fleet_recommendation_skips_no_change_by_default() -> None:
    from webarchiver.search.indexing import record_search_index_work_item_worker_fleet_recommendation

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    db = _FakeDb(
        {
            SearchIndexWorkItem: [],
            SearchIndexWorkerLease: [],
            SearchIndexWorkerFleetRecommendation: [],
        }
    )

    result = record_search_index_work_item_worker_fleet_recommendation(db, now=now)

    assert result["recommendation_result"] == "skipped_no_worker_fleet_change"
    assert result["recorded_recommendation_count"] == 0
    assert result["recommended_action"] == "no_worker_fleet_change"
    assert result["execution_policy"]["recommendation_ledger_write"] is False
    assert db.added == []
    assert db.flushed is False


def test_search_index_worker_fleet_recommendation_profile_summarizes_ledger_without_raw_keys() -> None:
    from webarchiver.search.indexing import search_index_worker_fleet_recommendation_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=7,
        recommendation_key="search-worker-fleet:secret-key",
        worker_group="primary",
        status="recorded",
        readiness_status="warning",
        recommended_action="scale_search_index_work_item_workers",
        recommended_worker_count=5,
        healthy_worker_count=2,
        worker_gap_count=3,
        ready_backlog_count=200,
        observed_workload_count=240,
        created_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
    )
    db = _FakeDb({SearchIndexWorkerFleetRecommendation: [row]})

    result = search_index_worker_fleet_recommendation_profile(
        db,
        limit=10,
        worker_group="primary",
        now=now,
    )

    assert result["profile"] == "search-index-worker-fleet-recommendation-ledger-profile-v1"
    assert result["recommendation_summary"]["recommendation_count"] == 1
    assert result["status_counts"] == {"recorded": 1}
    assert result["readiness_counts"] == {"warning": 1}
    assert result["recommended_action_counts"] == {"scale_search_index_work_item_workers": 1}
    assert result["recommendation_rows"][0]["recommendation_key_hash_prefix"]
    assert "secret-key" not in json.dumps(result, sort_keys=True)
    assert "metadata_only_worker_fleet_recommendation_ledger_scan" in result["limitations"]


def test_record_search_index_worker_fleet_target_writes_clamped_orchestrator_handoff() -> None:
    from webarchiver.search.indexing import record_search_index_worker_fleet_target

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    recommendation = SimpleNamespace(
        id=9,
        recommendation_key="search-worker-fleet:abc",
        worker_group="primary",
        status="recorded",
        readiness_status="critical",
        recommended_action="scale_out_search_index_workers",
        recommended_worker_count=6,
        healthy_worker_count=2,
        worker_gap_count=4,
        ready_backlog_count=240,
        recommendation_json={
            "profile": "search-index-worker-fleet-recommendation-compact-v1",
            "source_as_of": now.isoformat(),
            "readiness_status": "critical",
            "scaling_recommendation": {"recommended_action": "scale_out_search_index_workers"},
        },
        created_at=now,
    )
    db = _FakeDb(
        {
            SearchIndexWorkerFleetRecommendation: [recommendation],
            SearchIndexWorkerFleetTarget: [],
        }
    )

    result = record_search_index_worker_fleet_target(
        db,
        worker_group="primary",
        current_worker_count=2,
        min_worker_count=1,
        max_worker_count=5,
        now=now,
    )

    assert result["profile"] == "search-index-worker-fleet-target-record-v1"
    assert result["target_result"] == "recorded"
    assert result["orchestration_action"] == "scale_out"
    assert result["desired_worker_count"] == 5
    assert result["current_worker_count"] == 2
    assert result["target"]["external_orchestrator_handoff"] is True
    assert result["target"]["external_orchestrator_invoked"] is False
    assert result["target"]["kubernetes_api_called"] is False
    assert "orchestrator_handoff_only" in result["limitations"]
    assert "not_kubernetes_api_call" in result["limitations"]
    row = db.added[0]
    assert isinstance(row, SearchIndexWorkerFleetTarget)
    assert row.worker_group == "primary"
    assert row.status == "pending"
    assert row.orchestration_action == "scale_out"
    assert row.desired_worker_count == 5
    assert row.current_worker_count == 2
    assert row.source_recommendation_id == 9
    assert row.source_recommendation_key_hash_prefix == hashlib.sha256(
        b"search-worker-fleet:abc"
    ).hexdigest()[:16]
    assert row.target_json["worker_process_mutation"] is False
    assert db.flushed is True


def test_record_search_index_worker_fleet_target_skips_hold_steady_by_default() -> None:
    from webarchiver.search.indexing import record_search_index_worker_fleet_target

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    recommendation = SimpleNamespace(
        id=9,
        recommendation_key="search-worker-fleet:steady",
        worker_group="default",
        status="recorded",
        readiness_status="ok",
        recommended_action="no_worker_fleet_change",
        recommended_worker_count=2,
        healthy_worker_count=2,
        worker_gap_count=0,
        ready_backlog_count=10,
        recommendation_json={},
        created_at=now,
    )
    db = _FakeDb(
        {
            SearchIndexWorkerFleetRecommendation: [recommendation],
            SearchIndexWorkerFleetTarget: [],
        }
    )

    result = record_search_index_worker_fleet_target(db, now=now)

    assert result["target_result"] == "skipped_no_orchestration_change"
    assert result["recorded_target_count"] == 0
    assert result["orchestration_action"] == "hold_steady"
    assert db.added == []


def test_search_index_worker_fleet_target_profile_summarizes_target_ledger_without_raw_ids() -> None:
    from webarchiver.search.indexing import search_index_worker_fleet_target_profile

    created_at = datetime(2026, 5, 24, 12, 5, tzinfo=UTC)
    row = SimpleNamespace(
        id=4,
        target_key="target-key",
        worker_group="primary",
        status="pending",
        orchestration_action="scale_out",
        desired_worker_count=5,
        current_worker_count=2,
        min_worker_count=1,
        max_worker_count=10,
        source_recommendation_id=9,
        source_recommendation_key_hash_prefix="abc123",
        recommended_action="scale_out_search_index_workers",
        recommended_worker_count=5,
        healthy_worker_count=2,
        worker_gap_count=3,
        ready_backlog_count=200,
        created_at=created_at,
    )
    db = _FakeDb({SearchIndexWorkerFleetTarget: [row]})

    result = search_index_worker_fleet_target_profile(
        db,
        limit=10,
        worker_group="primary",
        now=created_at,
    )

    assert result["profile"] == "search-index-worker-fleet-target-profile-v1"
    assert result["source"] == "search_index_worker_fleet_targets"
    assert result["target_summary"]["target_count"] == 1
    assert result["status_counts"] == {"pending": 1}
    assert result["orchestration_action_counts"] == {"scale_out": 1}
    assert result["target_rows"][0]["target_key_hash_prefix"] == hashlib.sha256(
        b"target-key"
    ).hexdigest()[:16]
    assert result["target_rows"][0]["source_recommendation_key_hash_prefix"] == "abc123"
    assert "metadata_only_worker_fleet_target_ledger_scan" in result["limitations"]
    assert "not_worker_process_mutation" in result["limitations"]


def test_claim_next_search_index_worker_fleet_target_returns_one_time_token() -> None:
    from webarchiver.search.indexing import claim_next_search_index_worker_fleet_target

    now = datetime(2026, 5, 24, 12, 10, tzinfo=UTC)
    row = SimpleNamespace(
        id=41,
        target_key="target-key",
        worker_group="primary",
        status="pending",
        orchestration_action="scale_out",
        desired_worker_count=6,
        current_worker_count=2,
        min_worker_count=1,
        max_worker_count=10,
        source_recommendation_id=9,
        source_recommendation_key_hash_prefix="abc123",
        recommended_action="scale_out_search_index_workers",
        recommended_worker_count=6,
        healthy_worker_count=2,
        worker_gap_count=4,
        ready_backlog_count=240,
        attempt_count=0,
        max_attempts=3,
        target_json={"profile": "search-index-worker-fleet-target-compact-v1"},
        created_at=now,
    )
    db = _FakeDb({SearchIndexWorkerFleetTarget: [row]})

    result = claim_next_search_index_worker_fleet_target(
        db,
        orchestrator_id="orchestrator-a",
        worker_group="primary",
        visibility_timeout_seconds=120,
        now=now,
    )

    assert result["profile"] == "search-index-worker-fleet-target-claim-next-v1"
    assert result["claim_result"] == "claimed"
    assert result["claim_token"]
    assert result["claim_token_returned_once"] is True
    assert result["claim_token_hash_prefix"] == row.claim_token_hash[:16]
    assert result["target"]["desired_worker_count"] == 6
    assert row.status == "claimed"
    assert row.orchestrator_id_hash_prefix == hashlib.sha256(b"orchestrator-a").hexdigest()[:16]
    assert row.claimed_at == now
    assert row.claim_expires_at.isoformat() == "2026-05-24T12:12:00+00:00"
    assert row.attempt_count == 1
    assert row.target_json["last_claim"]["claim_token_hash_only_persisted"] is True
    assert "orchestrator-a" not in json.dumps(row.target_json, sort_keys=True)
    assert "claim_token_hash_only_persisted" in result["limitations"]
    assert "not_kubernetes_api_call" in result["limitations"]
    assert db.flushed is True


def test_complete_search_index_worker_fleet_target_records_external_result() -> None:
    from webarchiver.search.indexing import (
        claim_next_search_index_worker_fleet_target,
        complete_search_index_worker_fleet_target,
    )

    claimed_at = datetime(2026, 5, 24, 12, 10, tzinfo=UTC)
    completed_at = datetime(2026, 5, 24, 12, 11, tzinfo=UTC)
    row = SimpleNamespace(
        id=41,
        target_key="target-key",
        worker_group="primary",
        status="pending",
        orchestration_action="scale_out",
        desired_worker_count=6,
        current_worker_count=2,
        min_worker_count=1,
        max_worker_count=10,
        source_recommendation_id=9,
        source_recommendation_key_hash_prefix="abc123",
        recommended_action="scale_out_search_index_workers",
        recommended_worker_count=6,
        healthy_worker_count=2,
        worker_gap_count=4,
        ready_backlog_count=240,
        attempt_count=0,
        max_attempts=3,
        target_json={"profile": "search-index-worker-fleet-target-compact-v1"},
        created_at=claimed_at,
    )
    db = _FakeDb({SearchIndexWorkerFleetTarget: [row]})
    claim = claim_next_search_index_worker_fleet_target(
        db,
        orchestrator_id="orchestrator-a",
        worker_group="primary",
        now=claimed_at,
    )

    result = complete_search_index_worker_fleet_target(
        db,
        target_id=41,
        orchestrator_id="orchestrator-a",
        claim_token=str(claim["claim_token"]),
        completion_status="applied",
        observed_worker_count=6,
        now=completed_at,
    )

    assert result["profile"] == "search-index-worker-fleet-target-completion-v1"
    assert result["completion_result"] == "completed"
    assert result["completion_status"] == "applied"
    assert result["claim_token_hash_only_verified"] is True
    assert row.status == "applied"
    assert row.result_status == "applied"
    assert row.completed_at == completed_at
    assert row.applied_at == completed_at
    assert row.target_json["last_completion"]["observed_worker_count"] == 6
    assert row.target_json["last_completion"]["kubernetes_api_called_by_webarchiver"] is False
    assert "orchestrator-a" not in json.dumps(result, sort_keys=True)
    assert "external_orchestrator_result_recorded" in result["limitations"]
    assert "not_worker_process_mutation" in result["limitations"]


def test_complete_search_index_worker_fleet_target_rejects_bad_token() -> None:
    from webarchiver.search.indexing import (
        claim_next_search_index_worker_fleet_target,
        complete_search_index_worker_fleet_target,
    )

    now = datetime(2026, 5, 24, 12, 10, tzinfo=UTC)
    row = SimpleNamespace(
        id=41,
        target_key="target-key",
        worker_group="primary",
        status="pending",
        orchestration_action="scale_out",
        desired_worker_count=6,
        current_worker_count=2,
        min_worker_count=1,
        max_worker_count=10,
        source_recommendation_id=9,
        source_recommendation_key_hash_prefix="abc123",
        recommended_action="scale_out_search_index_workers",
        recommended_worker_count=6,
        healthy_worker_count=2,
        worker_gap_count=4,
        ready_backlog_count=240,
        attempt_count=0,
        max_attempts=3,
        target_json={},
        created_at=now,
    )
    db = _FakeDb({SearchIndexWorkerFleetTarget: [row]})
    claim_next_search_index_worker_fleet_target(db, orchestrator_id="orchestrator-a", now=now)

    result = complete_search_index_worker_fleet_target(
        db,
        target_id=41,
        orchestrator_id="orchestrator-a",
        claim_token="wrong-token",
        completion_status="applied",
        now=now,
    )

    assert result["completion_result"] == "claim_token_mismatch"
    assert row.status == "claimed"


def test_reclaim_expired_search_index_worker_fleet_targets_returns_target_to_pending() -> None:
    from webarchiver.search.indexing import reclaim_expired_search_index_worker_fleet_targets

    expired_at = datetime(2026, 5, 24, 12, 9, tzinfo=UTC)
    now = datetime(2026, 5, 24, 12, 10, tzinfo=UTC)
    claim_token_hash = hashlib.sha256(b"claim-token").hexdigest()
    orchestrator_hash = hashlib.sha256(b"orchestrator-a").hexdigest()
    row = SimpleNamespace(
        id=41,
        target_key="target-key",
        worker_group="primary",
        status="claimed",
        orchestration_action="scale_out",
        desired_worker_count=6,
        current_worker_count=2,
        attempt_count=1,
        max_attempts=3,
        claim_expires_at=expired_at,
        claimed_at=datetime(2026, 5, 24, 12, 7, tzinfo=UTC),
        claim_token_hash=claim_token_hash,
        orchestrator_id_hash=orchestrator_hash,
        orchestrator_id_hash_prefix=orchestrator_hash[:16],
        result_status="claimed",
        last_error_kind=None,
        completed_at=None,
        applied_at=None,
        target_json={"profile": "search-index-worker-fleet-target-compact-v1"},
    )
    db = _FakeDb({SearchIndexWorkerFleetTarget: [row]})

    result = reclaim_expired_search_index_worker_fleet_targets(
        db,
        limit=25,
        worker_group="primary",
        now=now,
    )

    assert result["profile"] == "search-index-worker-fleet-target-expired-claim-reclaim-v1"
    assert result["reclaim_result"] == "reclaimed"
    assert result["reclaimed_target_count"] == 1
    assert result["failed_target_count"] == 0
    assert result["target_rows"][0]["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert row.status == "pending"
    assert row.result_status == "reclaimed"
    assert row.last_error_kind == "target_claim_expired"
    assert row.claim_token_hash is None
    assert row.orchestrator_id_hash is None
    assert row.claim_expires_at is None
    assert row.target_json["last_reclaim"]["claim_token_hash_prefix"] == claim_token_hash[:16]
    assert "target_claim_reclaim_only" in result["limitations"]
    assert "not_kubernetes_api_call" in result["limitations"]
    assert db.flushed is True


def test_reclaim_expired_search_index_worker_fleet_targets_fails_after_max_attempts() -> None:
    from webarchiver.search.indexing import reclaim_expired_search_index_worker_fleet_targets

    expired_at = datetime(2026, 5, 24, 12, 9, tzinfo=UTC)
    now = datetime(2026, 5, 24, 12, 10, tzinfo=UTC)
    row = SimpleNamespace(
        id=42,
        target_key="target-key-2",
        worker_group="primary",
        status="claimed",
        orchestration_action="scale_in",
        desired_worker_count=2,
        current_worker_count=6,
        attempt_count=3,
        max_attempts=3,
        claim_expires_at=expired_at,
        claimed_at=datetime(2026, 5, 24, 12, 7, tzinfo=UTC),
        claim_token_hash=hashlib.sha256(b"claim-token").hexdigest(),
        orchestrator_id_hash=hashlib.sha256(b"orchestrator-a").hexdigest(),
        orchestrator_id_hash_prefix=hashlib.sha256(b"orchestrator-a").hexdigest()[:16],
        result_status="claimed",
        last_error_kind=None,
        completed_at=None,
        applied_at=None,
        target_json={},
    )
    db = _FakeDb({SearchIndexWorkerFleetTarget: [row]})

    result = reclaim_expired_search_index_worker_fleet_targets(db, now=now)

    assert result["reclaim_result"] == "failed"
    assert result["reclaimed_target_count"] == 0
    assert result["failed_target_count"] == 1
    assert row.status == "failed"
    assert row.result_status == "failed"
    assert row.last_error_kind == "target_claim_expired_max_attempts"
    assert row.completed_at == now
    assert row.target_json["last_reclaim"]["reclaim_result"] == "failed_max_attempts"


def test_record_search_index_work_item_worker_fleet_recommendation_skips_removed_ledger_for_real_session() -> None:
    from webarchiver.search.indexing import record_search_index_work_item_worker_fleet_recommendation

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_search_index_work_items_sqlite_table(connection)
        _create_search_index_worker_leases_sqlite_table(connection)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    try:
        db.add(
            SearchIndexWorkItem(
                queue_key="search-index:worker-fleet-recommendation",
                capture_kind="get",
                capture_id=7,
                source="capture_committed",
                status="pending",
                attempt_count=0,
                max_attempts=3,
                next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
                work_item_json={},
            )
        )
        db.commit()

        result = record_search_index_work_item_worker_fleet_recommendation(
            db,
            worker_group="primary",
            limit=10,
            target_ready_backlog_per_worker=1,
            now=now,
        )

        assert result["recommendation_result"] == "skipped_removed_ledger"
        assert result["recorded_recommendation_count"] == 0
        assert result["ledger_table"] is None
        assert result["removed_table"] == "search_index_worker_fleet_recommendations"
        assert result["removed_ledger_table_query"] is False
        assert result["recommended_action"] == "start_search_index_work_item_workers"
        assert result["execution_policy"]["recommendation_ledger_write"] is False
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "search_index_worker_fleet_recommendation_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_search_index_worker_fleet_recommendation_profile_skips_removed_ledger_for_real_session() -> None:
    from webarchiver.search.indexing import search_index_worker_fleet_recommendation_profile

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = search_index_worker_fleet_recommendation_profile(
            db,
            worker_group="primary",
            now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        )

        assert result["ledger_table"] is None
        assert result["removed_table"] == "search_index_worker_fleet_recommendations"
        assert result["removed_ledger_table_query"] is False
        assert result["ledger_status"] == "skipped_removed_ledger"
        assert result["recommendation_summary"]["recommendation_count"] == 0
        assert result["status_counts"] == {"skipped_removed_ledger": 1}
        assert result["execution_policy"]["removed_ledger_table_query"] is False
        assert "search_index_worker_fleet_recommendation_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_record_search_index_worker_fleet_target_skips_removed_ledgers_for_real_session() -> None:
    from webarchiver.search.indexing import record_search_index_worker_fleet_target

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = record_search_index_worker_fleet_target(
            db,
            worker_group="primary",
            current_worker_count=1,
            now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        )

        assert result["target_result"] == "skipped_removed_recommendation_ledger"
        assert result["recorded_target_count"] == 0
        assert result["recommendation_ledger_table"] is None
        assert result["target_ledger_table"] is None
        assert result["removed_table"] == "search_index_worker_fleet_recommendations"
        assert result["removed_target_table"] == "search_index_worker_fleet_targets"
        assert result["removed_ledger_table_query"] is False
        assert result["execution_policy"]["target_ledger_write"] is False
        assert result["execution_policy"]["removed_recommendation_ledger_table_query"] is False
        assert result["execution_policy"]["removed_target_ledger_table_query"] is False
        assert "search_index_worker_fleet_target_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_search_index_worker_fleet_target_profile_skips_removed_ledger_for_real_session() -> None:
    from webarchiver.search.indexing import search_index_worker_fleet_target_profile

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = search_index_worker_fleet_target_profile(
            db,
            worker_group="primary",
            now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        )

        assert result["ledger_table"] is None
        assert result["removed_table"] == "search_index_worker_fleet_targets"
        assert result["removed_ledger_table_query"] is False
        assert result["ledger_status"] == "skipped_removed_ledger"
        assert result["target_summary"]["target_count"] == 0
        assert result["status_counts"] == {"skipped_removed_ledger": 1}
        assert result["execution_policy"]["removed_target_ledger_table_query"] is False
        assert "search_index_worker_fleet_target_ledger_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_claim_complete_and_reclaim_worker_fleet_targets_skip_removed_ledger_for_real_session() -> None:
    from webarchiver.search.indexing import (
        claim_next_search_index_worker_fleet_target,
        complete_search_index_worker_fleet_target,
        reclaim_expired_search_index_worker_fleet_targets,
    )

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    try:
        claim = claim_next_search_index_worker_fleet_target(
            db,
            orchestrator_id="orchestrator-a",
            worker_group="primary",
            now=now,
        )
        assert claim["claim_result"] == "skipped_removed_ledger"
        assert claim["ledger_table"] is None
        assert claim["removed_table"] == "search_index_worker_fleet_targets"
        assert claim["removed_ledger_table_query"] is False
        assert claim["execution_policy"]["target_claim_mutation"] is False
        assert claim["execution_policy"]["removed_target_ledger_table_query"] is False

        completion = complete_search_index_worker_fleet_target(
            db,
            target_id=1,
            orchestrator_id="orchestrator-a",
            claim_token="claim-token",
            completion_status="applied",
            now=now,
        )
        assert completion["completion_result"] == "skipped_removed_ledger"
        assert completion["ledger_table"] is None
        assert completion["removed_table"] == "search_index_worker_fleet_targets"
        assert completion["removed_ledger_table_query"] is False
        assert completion["execution_policy"]["target_completion_mutation"] is False
        assert completion["execution_policy"]["removed_target_ledger_table_query"] is False

        reclaim = reclaim_expired_search_index_worker_fleet_targets(
            db,
            worker_group="primary",
            now=now,
        )
        assert reclaim["reclaim_result"] == "skipped_removed_ledger"
        assert reclaim["ledger_table"] is None
        assert reclaim["removed_table"] == "search_index_worker_fleet_targets"
        assert reclaim["removed_ledger_table_query"] is False
        assert reclaim["reclaimed_target_count"] == 0
        assert reclaim["execution_policy"]["expired_claim_scan"] is False
        assert reclaim["execution_policy"]["removed_target_ledger_table_query"] is False
        assert "search_index_worker_fleet_target_ledger_removed" in reclaim["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_acquire_search_index_worker_lease_writes_hash_only_response() -> None:
    from webarchiver.search.indexing import acquire_search_index_worker_lease

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    db = _FakeDb({SearchIndexWorkerLease: []})

    result = acquire_search_index_worker_lease(
        db,
        worker_id=" search-index-worker-a ",
        worker_group="primary",
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        now=now,
    )

    assert result["profile"] == "search-index-worker-lease-acquire-v1"
    assert result["lease_result"] == "acquired"
    assert result["worker_group"] == "primary"
    assert result["lease_generation"] == 1
    assert result["worker_id_hash_prefix"]
    assert result["raw_worker_id_returned"] is False
    assert db.flushed is True
    assert len(db.added) == 1
    row = db.added[0]
    assert isinstance(row, SearchIndexWorkerLease)
    assert row.worker_id == "search-index-worker-a"
    assert row.worker_id_hash_prefix == result["worker_id_hash_prefix"]
    assert row.worker_json["raw_worker_id_persisted_in_metadata"] is False
    assert "raw_worker_ids_not_returned" in result["limitations"]
    assert "search-index-worker-a" not in json.dumps(result, sort_keys=True)


def test_renew_search_index_worker_lease_requires_matching_active_generation() -> None:
    from webarchiver.search.indexing import renew_search_index_worker_lease

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=3,
        worker_id="search-index-worker-a",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-a").hexdigest()[:16],
        worker_group="primary",
        lease_generation=4,
        status="active",
        acquired_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_json={},
    )
    db = _FakeDb({SearchIndexWorkerLease: [row]})

    result = renew_search_index_worker_lease(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=4,
        now=now,
    )

    assert result["profile"] == "search-index-worker-lease-renewal-v1"
    assert result["lease_result"] == "renewed"
    assert result["lease_generation"] == 4
    assert row.renewed_at == now
    assert row.expires_at == datetime(2026, 5, 24, 12, 0, 30, tzinfo=UTC)
    assert row.worker_json["event_status"] == "renewed"
    assert result["raw_worker_id_returned"] is False
    assert "search-index-worker-a" not in json.dumps(result, sort_keys=True)


def test_release_search_index_worker_lease_marks_matching_generation_released_without_raw_worker_id() -> None:
    from webarchiver.search.indexing import release_search_index_worker_lease

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=3,
        worker_id="search-index-worker-a",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-a").hexdigest()[:16],
        worker_group="primary",
        lease_generation=4,
        status="active",
        acquired_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 11, 59, 30, tzinfo=UTC),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_json={},
    )
    db = _FakeDb({SearchIndexWorkerLease: [row]})

    result = release_search_index_worker_lease(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=4,
        now=now,
    )

    assert result["profile"] == "search-index-worker-lease-release-v1"
    assert result["lease_result"] == "released"
    assert result["release_result"] == "released"
    assert result["lease_generation"] == 4
    assert row.status == "released"
    assert row.renewed_at == now
    assert row.expires_at == now
    assert row.transition_count == 3
    assert row.worker_json["event_status"] == "released"
    assert row.worker_json["raw_worker_id_persisted_in_metadata"] is False
    assert result["raw_worker_id_returned"] is False
    assert db.flushed is True
    assert "raw_worker_ids_not_returned" in result["limitations"]
    assert "search-index-worker-a" not in json.dumps(result, sort_keys=True)


def test_release_search_index_worker_lease_refuses_mismatched_generation_without_mutation() -> None:
    from webarchiver.search.indexing import release_search_index_worker_lease

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=3,
        worker_id="search-index-worker-a",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-a").hexdigest()[:16],
        worker_group="primary",
        lease_generation=5,
        status="active",
        acquired_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_json={},
    )
    db = _FakeDb({SearchIndexWorkerLease: [row]})

    result = release_search_index_worker_lease(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=4,
        now=now,
    )

    assert result["profile"] == "search-index-worker-lease-release-v1"
    assert result["lease_result"] == "not_active"
    assert result["release_result"] == "not_active"
    assert result["execution_policy"]["lease_mutation"] is False
    assert row.status == "active"
    assert row.transition_count == 2
    assert db.flushed is False
    assert "search-index-worker-a" not in json.dumps(result, sort_keys=True)


def test_search_index_worker_lease_liveness_profile_summarizes_without_raw_worker_ids() -> None:
    from webarchiver.search.indexing import search_index_worker_lease_liveness_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    active = SimpleNamespace(
        id=1,
        worker_id="search-index-worker-a",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-a").hexdigest()[:16],
        worker_group="primary",
        lease_generation=1,
        status="active",
        renewed_at=datetime(2026, 5, 24, 11, 59, 45, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        heartbeat_interval_seconds=10,
        transition_count=0,
    )
    expiring = SimpleNamespace(
        id=2,
        worker_id="search-index-worker-b",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-b").hexdigest()[:16],
        worker_group="primary",
        lease_generation=2,
        status="active",
        renewed_at=datetime(2026, 5, 24, 11, 59, 50, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 12, 0, 5, tzinfo=UTC),
        heartbeat_interval_seconds=10,
        transition_count=1,
    )
    expired = SimpleNamespace(
        id=3,
        worker_id="search-index-worker-c",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-c").hexdigest()[:16],
        worker_group="primary",
        lease_generation=3,
        status="active",
        renewed_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        heartbeat_interval_seconds=10,
        transition_count=1,
    )
    other_group = SimpleNamespace(
        id=4,
        worker_id="search-index-worker-d",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-d").hexdigest()[:16],
        worker_group="secondary",
        lease_generation=1,
        status="active",
        renewed_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        heartbeat_interval_seconds=10,
        transition_count=0,
    )
    db = _FakeDb({SearchIndexWorkerLease: [active, expiring, expired, other_group]})

    result = search_index_worker_lease_liveness_profile(
        db,
        limit=10,
        worker_group="primary",
        now=now,
    )

    assert result["profile"] == "search-index-worker-lease-liveness-profile-v1"
    assert result["worker_group_filter"] == "primary"
    assert result["liveness_summary"]["worker_lease_count"] == 3
    assert result["liveness_summary"]["active_worker_count"] == 1
    assert result["liveness_summary"]["expiring_soon_worker_count"] == 1
    assert result["liveness_summary"]["expired_active_worker_count"] == 1
    assert result["liveness_counts"] == {"active": 1, "expiring_soon": 1, "expired_active": 1}
    assert result["execution_policy"]["raw_worker_id_returned"] is False
    assert "metadata_only_search_index_worker_lease_liveness_profile" in result["limitations"]
    assert "raw_worker_ids_not_returned" in result["limitations"]
    assert all(profile["raw_worker_id_returned"] is False for profile in result["lease_profiles"])
    serialized = json.dumps(result, sort_keys=True)
    assert "search-index-worker-a" not in serialized
    assert "search-index-worker-b" not in serialized
    assert "search-index-worker-c" not in serialized


def test_expire_stale_search_index_worker_leases_marks_expired_without_raw_worker_id() -> None:
    from webarchiver.search.indexing import expire_stale_search_index_worker_leases

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    expired = SimpleNamespace(
        id=1,
        worker_id="search-index-worker-expired",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-expired").hexdigest()[:16],
        worker_group="primary",
        lease_generation=4,
        status="active",
        acquired_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 11, 59, 30, tzinfo=UTC),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=2,
        worker_json={},
    )
    active = SimpleNamespace(
        id=2,
        worker_id="search-index-worker-active",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-active").hexdigest()[:16],
        worker_group="primary",
        lease_generation=1,
        status="active",
        acquired_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 24, 11, 59, 45, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=0,
        worker_json={},
    )
    other_group = SimpleNamespace(
        id=3,
        worker_id="search-index-worker-other",
        worker_id_hash_prefix=hashlib.sha256(b"search-index-worker-other").hexdigest()[:16],
        worker_group="secondary",
        lease_generation=1,
        status="active",
        acquired_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        renewed_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
        expires_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
        transition_count=0,
        worker_json={},
    )
    db = _FakeDb({SearchIndexWorkerLease: [expired, active, other_group]})

    result = expire_stale_search_index_worker_leases(db, limit=10, worker_group="primary", now=now)

    assert result["profile"] == "search-index-worker-lease-expire-stale-v1"
    assert result["worker_group_filter"] == "primary"
    assert result["expired_worker_lease_count"] == 1
    assert result["sample_coverage"]["expired_worker_lease_sampled_count"] == 1
    assert expired.status == "expired"
    assert expired.transition_count == 3
    assert expired.worker_json["event_status"] == "expired"
    assert active.status == "active"
    assert other_group.status == "active"
    assert db.flushed is True
    profile = result["expired_lease_profiles"][0]
    assert profile["worker_id_hash_prefix"] == expired.worker_id_hash_prefix
    assert profile["raw_worker_id_returned"] is False
    assert result["execution_policy"]["lease_mutation"] is True
    assert "bounded_search_index_worker_lease_expire_stale" in result["limitations"]
    serialized = json.dumps(result, sort_keys=True)
    assert "search-index-worker-expired" not in serialized
    assert "search-index-worker-active" not in serialized
    assert "search-index-worker-other" not in serialized


def test_search_index_work_item_liveness_alert_profile_derives_low_cardinality_alerts() -> None:
    from webarchiver.search.indexing import search_index_work_item_liveness_alert_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    rows = [
        SimpleNamespace(
            id=1,
            queue_key="search-index:expiring",
            capture_kind="site_payload",
            capture_id=8,
            source="capture_committed",
            status="claimed",
            attempt_count=2,
            max_attempts=3,
            claimed_by="worker-a",
            lease_expires_at=datetime(2026, 5, 24, 12, 0, 30, tzinfo=UTC),
            work_item_json={
                "last_heartbeat": {
                    "heartbeat_at": "2026-05-24T11:56:00+00:00",
                    "worker_id": "worker-a",
                    "worker_stage": "reading_payload",
                }
            },
        ),
        SimpleNamespace(
            id=2,
            queue_key="search-index:expired",
            capture_kind="post",
            capture_id=9,
            source="capture_committed",
            status="claimed",
            attempt_count=1,
            max_attempts=3,
            claimed_by="worker-b",
            lease_expires_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
            work_item_json={},
        ),
    ]
    db = _FakeDb({SearchIndexWorkItem: rows})

    result = search_index_work_item_liveness_alert_profile(
        db,
        limit=10,
        expiring_soon_seconds=60,
        heartbeat_stale_after_seconds=120,
        expiring_soon_warning_threshold=1,
        expiring_soon_critical_threshold=5,
        expired_lease_warning_threshold=1,
        expired_lease_critical_threshold=1,
        missing_lease_warning_threshold=1,
        missing_lease_critical_threshold=5,
        stale_heartbeat_warning_threshold=1,
        stale_heartbeat_critical_threshold=5,
        missing_heartbeat_warning_threshold=1,
        missing_heartbeat_critical_threshold=5,
        oldest_expired_lease_age_warning_seconds=60,
        oldest_expired_lease_age_critical_seconds=300,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-liveness-alert-profile-v1"
    assert result["alert_status"] == "critical"
    assert result["alert_counts"] == {"ok": 1, "warning": 4, "critical": 1}
    alerts = {alert["alert_name"]: alert for alert in result["alerts"]}
    assert alerts["expiring_soon_claimed_work_items"]["severity"] == "warning"
    assert alerts["expired_claimed_work_items"]["severity"] == "critical"
    assert alerts["stale_heartbeat_claimed_work_items"]["severity"] == "warning"
    assert alerts["missing_heartbeat_claimed_work_items"]["severity"] == "warning"
    assert alerts["oldest_expired_lease_age_seconds"]["observed_value"] == 120
    assert result["liveness_summary"]["expired_lease_count"] == 1
    assert result["heartbeat_status_counts"] == {
        "active_heartbeat": 0,
        "stale_heartbeat": 1,
        "missing_heartbeat": 1,
    }
    assert result["execution_policy"]["derived_from_liveness_profile"] is True
    assert result["execution_policy"]["heartbeat_metadata_only"] is True
    assert result["execution_policy"]["queue_mutation"] is False
    assert "bounded_search_index_work_item_liveness_alert_profile" in result["limitations"]
    assert "heartbeat_metadata_only" in result["limitations"]
    assert "not_notification_delivery" in result["limitations"]
    assert "raw_urls_not_returned" in result["limitations"]


def test_search_index_work_item_slo_profile_combines_queue_and_liveness_alerts() -> None:
    from webarchiver.search.indexing import search_index_work_item_slo_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    claimed_stale = SimpleNamespace(
        id=2,
        queue_key="search-index:claimed",
        capture_kind="site_payload",
        capture_id=81,
        source="coverage_repair_sweeper",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        claimed_by="worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "last_heartbeat": {
                "worker_id": "worker-a",
                "worker_stage": "indexing_document",
                "heartbeat_at": "2026-05-24T11:30:00+00:00",
            },
            "claim": {
                "claim_token_hash": "a" * 64,
                "claim_token_hash_prefix": "a" * 16,
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due, claimed_stale]})

    result = search_index_work_item_slo_profile(
        db,
        limit=10,
        heartbeat_stale_after_seconds=120,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-slo-profile-v1"
    assert result["slo_status"] == "warning"
    assert result["queue_alert_status"] == "warning"
    assert result["liveness_alert_status"] == "warning"
    assert result["error_budget_summary"]["violating_objective_count"] >= 2
    objective_names = {objective["objective_name"] for objective in result["objectives"]}
    assert "queue.pending_due_work_items" in objective_names
    assert "worker_liveness.stale_heartbeat_claimed_work_items" in objective_names
    assert result["execution_policy"]["derived_from_alert_profiles"] is True
    assert "search_index_work_item_slo_profile" in result["limitations"]
    assert "not_prometheus_rule_engine" in result["limitations"]
    assert "not_notification_delivery" in result["limitations"]


def test_search_index_work_item_prometheus_metrics_renders_low_cardinality_snapshot() -> None:
    from webarchiver.search.indexing import search_index_work_item_prometheus_metrics

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    claimed_stale = SimpleNamespace(
        id=2,
        queue_key="search-index:claimed",
        capture_kind="site_payload",
        capture_id=81,
        source="coverage_repair_sweeper",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        claimed_by="worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "last_heartbeat": {
                "worker_id": "worker-a",
                "worker_stage": "indexing_document",
                "heartbeat_at": "2026-05-24T11:30:00+00:00",
            },
            "claim": {
                "claim_token_hash": "a" * 64,
                "claim_token_hash_prefix": "a" * 16,
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due, claimed_stale]})

    text = search_index_work_item_prometheus_metrics(
        db,
        limit=10,
        heartbeat_stale_after_seconds=120,
        now=now,
    )

    assert text.endswith("\n")
    assert "# TYPE webarchiver_search_work_item_slo_status gauge" in text
    assert "webarchiver_search_work_item_slo_status 1" in text
    assert 'webarchiver_search_work_item_objectives_total{state="warning"}' in text
    assert "webarchiver_search_work_item_error_budget_violating_objectives" in text
    assert (
        'webarchiver_search_work_item_objective_observed_value{category="queue",'
        'objective="pending_due_work_items",state="warning"} 1'
    ) in text
    assert "worker-a" not in text
    assert "search-index:pending" not in text
    assert "claim_token" not in text
    assert "aaaaaaaaaaaaaaaa" not in text


def test_search_index_work_item_prometheus_alert_rules_render_template_without_runtime_state() -> None:
    from webarchiver.search.indexing import search_index_work_item_prometheus_alert_rules

    text = search_index_work_item_prometheus_alert_rules()

    assert text.startswith("# profile: search-index-work-item-prometheus-alert-rules-v1")
    assert "alert: WebArchiverSearchWorkItemSloCritical" in text
    assert "webarchiver_search_work_item_slo_status >= 2" in text
    assert "webarchiver_search_work_item_error_budget_violating_objectives > 0" in text
    assert "GET /api/search/work-item-runbook-profile" in text
    assert "not_prometheus_rule_engine" in text
    assert "worker-a" not in text
    assert "claim_token" not in text


def test_search_index_work_item_runbook_profile_recommends_actions_without_worker_ids() -> None:
    from webarchiver.search.indexing import search_index_work_item_runbook_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    claimed_stale = SimpleNamespace(
        id=2,
        queue_key="search-index:claimed",
        capture_kind="site_payload",
        capture_id=81,
        source="coverage_repair_sweeper",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        claimed_by="worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "last_heartbeat": {
                "worker_id": "worker-a",
                "worker_stage": "indexing_document",
                "heartbeat_at": "2026-05-24T11:30:00+00:00",
            },
            "claim": {
                "claim_token_hash": "a" * 64,
                "claim_token_hash_prefix": "a" * 16,
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due, claimed_stale]})

    result = search_index_work_item_runbook_profile(
        db,
        limit=10,
        heartbeat_stale_after_seconds=120,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-runbook-profile-v1"
    assert result["runbook_status"] == "warning"
    assert result["recommended_action_count"] >= 2
    action_names = {action["recommended_action"] for action in result["recommended_actions"]}
    assert "start_or_scale_search_index_work_item_consumers" in action_names
    assert "check_search_index_worker_process_and_heartbeat_calls" in action_names
    assert result["execution_policy"]["metadata_only"] is True
    assert result["execution_policy"]["notification_delivery"] is False
    assert "metadata_only_runbook_profile" in result["limitations"]
    assert "not_auto_remediation" in result["limitations"]
    assert "worker-a" not in str(result)
    assert "aaaaaaaaaaaaaaaa" not in str(result)


def test_deliver_search_index_work_item_alert_webhook_dry_run_builds_low_cardinality_payload() -> None:
    from webarchiver.search.indexing import deliver_search_index_work_item_alert_webhook

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    claimed_stale = SimpleNamespace(
        id=2,
        queue_key="search-index:claimed",
        capture_kind="site_payload",
        capture_id=81,
        source="coverage_repair_sweeper",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        claimed_by="worker-a",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={
            "last_heartbeat": {
                "worker_id": "worker-a",
                "worker_stage": "indexing_document",
                "heartbeat_at": "2026-05-24T11:30:00+00:00",
            },
            "claim": {
                "claim_token_hash": "a" * 64,
                "claim_token_hash_prefix": "a" * 16,
            },
        },
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due, claimed_stale]})

    result = deliver_search_index_work_item_alert_webhook(
        db,
        webhook_url="https://alerts.example.test/search",
        dry_run=True,
        limit=10,
        heartbeat_stale_after_seconds=120,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-alert-webhook-notification-v1"
    assert result["delivery_result"] == "dry_run"
    assert result["notification_required"] is True
    assert result["sent"] is False
    assert result["webhook_url_hash_prefix"]
    assert "alerts.example.test" not in str(result)
    assert result["payload"]["profile"] == "search-index-work-item-alert-webhook-payload-v1"
    assert result["payload"]["delivery_boundaries"]["worker_ids_included"] is False
    assert result["execution_policy"]["notification_delivery"] is False
    assert "explicit_send_required" in result["limitations"]
    assert "worker-a" not in str(result)
    assert "aaaaaaaaaaaaaaaa" not in str(result)


def test_deliver_search_index_work_item_alert_webhook_sends_https_payload(monkeypatch) -> None:
    from webarchiver.search import indexing as indexing_module
    from webarchiver.search.indexing import deliver_search_index_work_item_alert_webhook

    class _FakeResponse:
        status = 204

        def __enter__(self) -> "_FakeResponse":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    captured: dict[str, object] = {}

    def fake_urlopen(request: object, timeout: int) -> _FakeResponse:
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse()

    monkeypatch.setattr(indexing_module.urllib_request, "urlopen", fake_urlopen)
    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due]})

    result = deliver_search_index_work_item_alert_webhook(
        db,
        webhook_url="https://alerts.example.test/search",
        dry_run=False,
        timeout_seconds=7,
        limit=10,
        now=now,
    )

    request = captured["request"]
    body = json.loads(request.data.decode("utf-8"))
    assert captured["timeout"] == 7
    assert request.full_url == "https://alerts.example.test/search"
    assert request.get_method() == "POST"
    assert body["profile"] == "search-index-work-item-alert-webhook-payload-v1"
    assert body["delivery_boundaries"]["webhook_url_included"] is False
    assert result["delivery_result"] == "sent"
    assert result["sent"] is True
    assert result["http_status"] == 204
    assert result["execution_policy"]["notification_delivery"] is True
    assert "alerts.example.test" not in str(result)


def test_deliver_search_index_work_item_alert_webhook_rejects_insecure_http_by_default() -> None:
    from webarchiver.search.indexing import deliver_search_index_work_item_alert_webhook

    db = _FakeDb({SearchIndexWorkItem: []})

    try:
        deliver_search_index_work_item_alert_webhook(
            db,
            webhook_url="http://alerts.example.test/search",
            dry_run=True,
        )
    except ValueError as exc:
        assert "https" in str(exc)
    else:
        raise AssertionError("expected insecure webhook URL to be rejected")


def test_enqueue_search_index_work_item_alert_notification_persists_hash_only_payload() -> None:
    from webarchiver.search.indexing import enqueue_search_index_work_item_alert_notification

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    pending_due = SimpleNamespace(
        id=1,
        queue_key="search-index:pending",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
        claimed_by=None,
        lease_expires_at=None,
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    db = _FakeDb({SearchIndexWorkItem: [pending_due], SearchIndexAlertNotification: []})

    result = enqueue_search_index_work_item_alert_notification(
        db,
        webhook_url="https://alerts.example.test/search",
        target_key="primary-alert-target",
        limit=10,
        now=now,
    )

    assert result["profile"] == "search-index-work-item-alert-notification-enqueue-v1"
    assert result["enqueue_result"] == "enqueued"
    assert result["enqueued_notification_count"] == 1
    assert result["target_url_hash_prefix"]
    assert "alerts.example.test" not in str(result)
    assert "webhook_url_hash_only_persisted" in result["limitations"]
    row = db.added[0]
    assert isinstance(row, SearchIndexAlertNotification)
    assert row.notification_key.startswith("search-alert:")
    assert row.target_key == "primary-alert-target"
    assert row.status == "pending"
    assert row.payload_json["profile"] == "search-index-work-item-alert-webhook-payload-v1"
    assert row.payload_json["delivery_boundaries"]["webhook_url_included"] is False
    assert row.delivery_json["webhook_url_persisted"] is False
    assert "alerts.example.test" not in json.dumps(row.payload_json, sort_keys=True)
    assert "alerts.example.test" not in json.dumps(row.delivery_json, sort_keys=True)
    assert db.flushed is True


def test_enqueue_search_index_work_item_alert_notification_skips_below_threshold() -> None:
    from webarchiver.search.indexing import enqueue_search_index_work_item_alert_notification

    db = _FakeDb({SearchIndexWorkItem: [], SearchIndexAlertNotification: []})

    result = enqueue_search_index_work_item_alert_notification(
        db,
        webhook_url="https://alerts.example.test/search",
        min_status="warning",
        now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
    )

    assert result["enqueue_result"] == "skipped_below_threshold"
    assert result["notification_required"] is False
    assert db.added == []
    assert db.flushed is False
    assert "alerts.example.test" not in str(result)


def _create_search_index_work_items_sqlite_table(connection: object) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE search_index_work_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                queue_key VARCHAR(96) NOT NULL UNIQUE,
                capture_kind VARCHAR(16) NOT NULL,
                capture_id INTEGER NOT NULL,
                source VARCHAR(64) NOT NULL,
                status VARCHAR(32) NOT NULL,
                attempt_count INTEGER NOT NULL,
                max_attempts INTEGER NOT NULL,
                next_attempt_at DATETIME NOT NULL,
                claimed_by VARCHAR(255),
                lease_expires_at DATETIME,
                last_result_status VARCHAR(32),
                last_error_kind VARCHAR(120),
                work_item_json JSON NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )


def _create_search_index_worker_leases_sqlite_table(connection: object) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE search_index_worker_leases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                worker_id VARCHAR(255) NOT NULL,
                worker_id_hash_prefix VARCHAR(16) NOT NULL,
                worker_group VARCHAR(96) NOT NULL,
                lease_generation INTEGER NOT NULL,
                status VARCHAR(32) NOT NULL,
                acquired_at DATETIME NOT NULL,
                renewed_at DATETIME NOT NULL,
                expires_at DATETIME NOT NULL,
                lease_duration_seconds INTEGER NOT NULL,
                heartbeat_interval_seconds INTEGER NOT NULL,
                transition_count INTEGER NOT NULL,
                worker_json JSON NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
            )
            """
        )
    )


def test_enqueue_search_index_work_item_alert_notification_skips_removed_queue_for_real_session() -> None:
    from webarchiver.search.indexing import enqueue_search_index_work_item_alert_notification

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    with engine.begin() as connection:
        _create_search_index_work_items_sqlite_table(connection)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    try:
        db.add(
            SearchIndexWorkItem(
                queue_key="search-index:pending",
                capture_kind="get",
                capture_id=7,
                source="capture_committed",
                status="pending",
                attempt_count=0,
                max_attempts=3,
                next_attempt_at=datetime(2026, 5, 24, 11, 50, tzinfo=UTC),
                work_item_json={},
            )
        )
        db.commit()

        result = enqueue_search_index_work_item_alert_notification(
            db,
            webhook_url="https://alerts.example.test/search",
            target_key="primary-alert-target",
            limit=10,
            now=now,
        )

        assert result["enqueue_result"] == "skipped_removed_queue"
        assert result["enqueued_notification_count"] == 0
        assert result["notification_required"] is True
        assert result["queue_table"] is None
        assert result["removed_table"] == "search_index_alert_notifications"
        assert result["removed_queue_table_query"] is False
        assert result["execution_policy"]["durable_notification_queue"] is False
        assert result["execution_policy"]["removed_queue_table_query"] is False
        assert "search_index_alert_notification_queue_removed" in result["limitations"]
        assert "alerts.example.test" not in str(result)
    finally:
        db.close()
        engine.dispose()


def test_deliver_next_search_index_work_item_alert_notification_dry_run_does_not_mutate() -> None:
    from webarchiver.search.indexing import deliver_next_search_index_work_item_alert_notification

    webhook_url = "https://alerts.example.test/search"
    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=9,
        target_key="primary-alert-target",
        target_url_hash_prefix=hashlib.sha256(webhook_url.encode("utf-8")).hexdigest()[:16],
        status="pending",
        next_attempt_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        attempt_count=0,
        max_attempts=3,
        payload_json={"profile": "search-index-work-item-alert-webhook-payload-v1"},
        delivery_json=None,
    )
    db = _FakeDb({SearchIndexAlertNotification: [row]})

    result = deliver_next_search_index_work_item_alert_notification(
        db,
        webhook_url=webhook_url,
        target_key="primary-alert-target",
        dry_run=True,
        now=now,
    )

    assert result["delivery_result"] == "dry_run"
    assert result["sent"] is False
    assert result["notification_status"] == "pending"
    assert row.status == "pending"
    assert row.attempt_count == 0
    assert db.flushed is False
    assert "alerts.example.test" not in str(result)


def test_deliver_next_search_index_work_item_alert_notification_sends_and_updates_ledger(monkeypatch) -> None:
    from webarchiver.search import indexing as indexing_module
    from webarchiver.search.indexing import deliver_next_search_index_work_item_alert_notification

    class _FakeResponse:
        status = 202

        def __enter__(self) -> "_FakeResponse":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    captured: dict[str, object] = {}

    def fake_urlopen(request: object, timeout: int) -> _FakeResponse:
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse()

    monkeypatch.setattr(indexing_module.urllib_request, "urlopen", fake_urlopen)
    webhook_url = "https://alerts.example.test/search"
    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=9,
        target_key="primary-alert-target",
        target_url_hash_prefix=hashlib.sha256(webhook_url.encode("utf-8")).hexdigest()[:16],
        status="pending",
        next_attempt_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        attempt_count=0,
        max_attempts=3,
        payload_json={"profile": "search-index-work-item-alert-webhook-payload-v1", "alert_status": "warning"},
        delivery_json=None,
    )
    db = _FakeDb({SearchIndexAlertNotification: [row]})

    result = deliver_next_search_index_work_item_alert_notification(
        db,
        webhook_url=webhook_url,
        target_key="primary-alert-target",
        dry_run=False,
        timeout_seconds=9,
        now=now,
    )

    request = captured["request"]
    body = json.loads(request.data.decode("utf-8"))
    assert captured["timeout"] == 9
    assert request.full_url == webhook_url
    assert body["profile"] == "search-index-work-item-alert-webhook-payload-v1"
    assert result["delivery_result"] == "sent"
    assert result["sent"] is True
    assert result["http_status"] == 202
    assert row.status == "sent"
    assert row.attempt_count == 1
    assert row.delivered_at == now
    assert row.last_http_status == 202
    assert row.delivery_json["webhook_url_persisted"] is False
    assert db.flushed is True
    assert "alerts.example.test" not in str(result)
    assert "alerts.example.test" not in json.dumps(row.delivery_json, sort_keys=True)


def test_deliver_next_search_index_work_item_alert_notification_rejects_target_hash_mismatch() -> None:
    from webarchiver.search.indexing import deliver_next_search_index_work_item_alert_notification

    row = SimpleNamespace(
        id=9,
        target_key="primary-alert-target",
        target_url_hash_prefix="0" * 16,
        status="pending",
        next_attempt_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        attempt_count=0,
        max_attempts=3,
        payload_json={"profile": "search-index-work-item-alert-webhook-payload-v1"},
        delivery_json=None,
    )
    db = _FakeDb({SearchIndexAlertNotification: [row]})

    result = deliver_next_search_index_work_item_alert_notification(
        db,
        webhook_url="https://alerts.example.test/search",
        target_key="primary-alert-target",
        dry_run=False,
        now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
    )

    assert result["delivery_result"] == "target_url_hash_mismatch"
    assert result["sent"] is False
    assert row.status == "pending"
    assert row.attempt_count == 0
    assert db.flushed is False
    assert "alerts.example.test" not in str(result)


def test_deliver_next_search_index_work_item_alert_notification_skips_removed_queue_for_real_session() -> None:
    from webarchiver.search.indexing import deliver_next_search_index_work_item_alert_notification

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = deliver_next_search_index_work_item_alert_notification(
            db,
            webhook_url="https://alerts.example.test/search",
            target_key="primary-alert-target",
            dry_run=True,
            now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        )

        assert result["delivery_result"] == "skipped_removed_queue"
        assert result["sent"] is False
        assert result["queue_table"] is None
        assert result["removed_table"] == "search_index_alert_notifications"
        assert result["removed_queue_table_query"] is False
        assert result["execution_policy"]["durable_notification_queue"] is False
        assert result["execution_policy"]["removed_queue_table_query"] is False
        assert "search_index_alert_notification_queue_removed" in result["limitations"]
        assert "alerts.example.test" not in str(result)
    finally:
        db.close()
        engine.dispose()


def test_search_index_alert_notification_queue_profile_summarizes_delivery_state_without_payload_body() -> None:
    from webarchiver.search.indexing import search_index_alert_notification_queue_profile

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    due = SimpleNamespace(
        id=1,
        notification_key="search-alert:due",
        target_key="primary-alert-target",
        target_url_hash_prefix="a" * 16,
        notification_kind="search_work_item_slo",
        status="pending",
        min_status="warning",
        alert_status="critical",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 55, tzinfo=UTC),
        created_at=datetime(2026, 5, 24, 11, 30, tzinfo=UTC),
        last_http_status=503,
        last_error_kind="HTTPError",
        payload_json={
            "profile": "search-index-work-item-alert-webhook-payload-v1",
            "secret_like_payload_body": "do-not-return",
        },
        delivery_json={"profile": "search-index-work-item-alert-notification-delivery-result-v1"},
    )
    delayed = SimpleNamespace(
        id=2,
        notification_key="search-alert:delayed",
        target_key="primary-alert-target",
        target_url_hash_prefix="b" * 16,
        notification_kind="search_work_item_slo",
        status="pending",
        min_status="critical",
        alert_status="critical",
        attempt_count=0,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        created_at=datetime(2026, 5, 24, 11, 45, tzinfo=UTC),
        last_http_status=None,
        last_error_kind=None,
        payload_json={"profile": "search-index-work-item-alert-webhook-payload-v1"},
        delivery_json=None,
    )
    sent = SimpleNamespace(
        id=3,
        notification_key="search-alert:sent",
        target_key="secondary-alert-target",
        target_url_hash_prefix="c" * 16,
        notification_kind="search_work_item_slo",
        status="sent",
        min_status="warning",
        alert_status="warning",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 0, tzinfo=UTC),
        created_at=datetime(2026, 5, 24, 10, 0, tzinfo=UTC),
        last_http_status=204,
        last_error_kind=None,
        payload_json={"profile": "search-index-work-item-alert-webhook-payload-v1"},
        delivery_json={"profile": "search-index-work-item-alert-notification-delivery-result-v1"},
    )
    db = _FakeDb({SearchIndexAlertNotification: [due, delayed, sent]})

    result = search_index_alert_notification_queue_profile(
        db,
        limit=10,
        target_key="primary-alert-target",
        now=now,
    )

    assert result["profile"] == "search-index-alert-notification-queue-profile-v1"
    assert result["source"] == "search_index_alert_notifications"
    assert result["target_key_filter"] == "primary-alert-target"
    assert result["sample_coverage"]["sampled_notification_count"] == 2
    assert result["notification_status_counts"] == {"pending": 2}
    assert result["alert_status_counts"] == {"critical": 2}
    assert result["error_kind_counts"] == {"HTTPError": 1}
    assert result["http_status_counts"] == {"503": 1}
    assert result["delivery_summary"]["pending_due_count"] == 1
    assert result["delivery_summary"]["pending_delayed_count"] == 1
    assert result["delivery_summary"]["retry_pending_count"] == 1
    assert result["delivery_summary"]["oldest_due_age_seconds"] == 300
    assert result["delivery_summary"]["oldest_pending_created_age_seconds"] == 1800
    assert result["execution_policy"]["notification_delivery"] is False
    assert "bounded_search_index_alert_notification_queue_profile" in result["limitations"]
    assert "raw_webhook_urls_not_returned" in result["limitations"]
    assert result["notification_profiles"][0]["payload_profile"] == "search-index-work-item-alert-webhook-payload-v1"
    assert result["notification_profiles"][0]["webhook_url_returned"] is False
    assert "do-not-return" not in str(result)
    assert "alerts.example.test" not in str(result)


def test_search_index_alert_notification_queue_profile_skips_removed_queue_for_real_session() -> None:
    from webarchiver.search.indexing import search_index_alert_notification_queue_profile

    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()
    try:
        result = search_index_alert_notification_queue_profile(
            db,
            target_key="primary-alert-target",
            now=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        )

        assert result["queue_table"] is None
        assert result["removed_table"] == "search_index_alert_notifications"
        assert result["removed_queue_table_query"] is False
        assert result["queue_status"] == "skipped_removed_queue"
        assert result["sample_coverage"]["sampled_notification_count"] == 0
        assert result["notification_status_counts"] == {"skipped_removed_queue": 1}
        assert result["execution_policy"]["removed_queue_table_query"] is False
        assert "search_index_alert_notification_queue_removed" in result["limitations"]
    finally:
        db.close()
        engine.dispose()


def test_reclaim_expired_search_index_work_items_resets_or_dead_letters_claims() -> None:
    from webarchiver.search.indexing import reclaim_expired_search_index_work_items

    now = datetime(2026, 5, 24, 12, 0, tzinfo=UTC)
    reclaimable = SimpleNamespace(
        id=1,
        queue_key="search-index:reclaim",
        capture_kind="get",
        capture_id=7,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 0, tzinfo=UTC),
        claimed_by="worker-a",
        lease_expires_at=datetime(2026, 5, 24, 11, 59, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    dead_letter = SimpleNamespace(
        id=2,
        queue_key="search-index:dead",
        capture_kind="post",
        capture_id=8,
        source="capture_committed",
        status="claimed",
        attempt_count=3,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 11, 0, tzinfo=UTC),
        claimed_by="worker-b",
        lease_expires_at=datetime(2026, 5, 24, 11, 58, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    active_claim = SimpleNamespace(
        id=3,
        queue_key="search-index:active",
        capture_kind="get",
        capture_id=9,
        source="capture_committed",
        status="claimed",
        attempt_count=1,
        max_attempts=3,
        next_attempt_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
        claimed_by="worker-c",
        lease_expires_at=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
        last_result_status=None,
        last_error_kind=None,
        work_item_json={},
    )
    db = _FakeDb({SearchIndexWorkItem: [reclaimable, dead_letter, active_claim]})

    result = reclaim_expired_search_index_work_items(db, limit=10, retry_delay_seconds=60, now=now)

    assert result["profile"] == "search-index-work-item-expired-claim-reclaim-v1"
    assert result["reclaimed_work_item_count"] == 1
    assert result["dead_lettered_work_item_count"] == 1
    assert result["sample_coverage"]["expired_claim_sampled_count"] == 2
    assert reclaimable.status == "pending"
    assert reclaimable.claimed_by is None
    assert reclaimable.lease_expires_at is None
    assert reclaimable.next_attempt_at.isoformat() == "2026-05-24T12:01:00+00:00"
    assert reclaimable.last_result_status == "lease_expired_reclaimed"
    assert reclaimable.last_error_kind == "LeaseExpired"
    assert dead_letter.status == "failed"
    assert dead_letter.claimed_by is None
    assert dead_letter.last_result_status == "lease_expired_dead_lettered"
    assert active_claim.status == "claimed"
    assert db.flushed is True
    profile = result["reclaim_profiles"][0]
    assert profile["queue_key_hash_prefix"]
    assert profile["raw_url_returned"] is False
    assert profile["payload_bytes_returned"] is False
    assert profile["artifact_path_returned"] is False
    assert result["execution_policy"]["queue_mutation"] is True
    assert "bounded_search_index_work_item_expired_claim_reclaim" in result["limitations"]


def test_enqueue_missing_capture_search_index_work_items_writes_compact_repair_queue_rows() -> None:
    from webarchiver.search.indexing import enqueue_missing_capture_search_index_work_items

    get_capture = SimpleNamespace(id=7, is_deleted=False, finished_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC))
    post_capture = SimpleNamespace(id=8, is_deleted=False, finished_at=datetime(2026, 5, 24, 12, 1, tzinfo=UTC))
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [post_capture], SearchIndexWorkItem: []})

    result = enqueue_missing_capture_search_index_work_items(
        db,
        limit=1,
        source="coverage_repair_sweeper",
        max_attempts=5,
        now=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
    )

    assert result["profile"] == "search-index-coverage-repair-enqueue-sweep-v1"
    assert result["sample_coverage"] == {
        "limit": 1,
        "candidate_count": 1,
        "candidate_sample_truncated": True,
    }
    assert result["enqueued_work_item_count"] == 1
    assert result["skipped_existing_work_item_count"] == 0
    assert "bounded_search_index_coverage_repair_enqueue_sweep" in result["limitations"]
    row = db.added[0]
    assert isinstance(row, SearchIndexWorkItem)
    assert row.capture_kind == "get"
    assert row.capture_id == 7
    assert row.source == "coverage_repair_sweeper"
    assert row.max_attempts == 5
    assert row.status == "pending"
    assert row.work_item_json["repair_source"] == "missing_capture_search_document_sweeper"
    assert row.work_item_json["raw_url_persisted"] is False
    repair_profile = result["repair_profiles"][0]
    assert repair_profile["repair_result"] == "enqueued"
    assert repair_profile["queue_key_hash_prefix"]
    assert repair_profile["raw_url_returned"] is False
    assert repair_profile["payload_bytes_returned"] is False
    assert repair_profile["artifact_path_returned"] is False


def test_enqueue_missing_capture_search_index_work_items_skips_existing_queue_row() -> None:
    from webarchiver.search.indexing import enqueue_missing_capture_search_index_work_items

    get_capture = SimpleNamespace(id=7, is_deleted=False, finished_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC))
    existing = SimpleNamespace(id=99, status="pending")
    db = _FakeDb({GetCapture: [get_capture], SearchIndexWorkItem: [existing]})

    result = enqueue_missing_capture_search_index_work_items(
        db,
        limit=10,
        now=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
    )

    assert result["enqueued_work_item_count"] == 0
    assert result["skipped_existing_work_item_count"] == 1
    assert db.added == []
    assert result["repair_profiles"][0]["repair_result"] == "skipped_existing_work_item"
    assert result["repair_profiles"][0]["work_item_id"] == 99


def test_enqueue_missing_capture_search_index_work_items_includes_generated_site_payloads() -> None:
    from webarchiver.search.indexing import enqueue_missing_capture_search_index_work_items

    payload = SimpleNamespace(
        id=81,
        storage_decision="stored",
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/payload.json",
        created_at=datetime(2026, 5, 24, 12, 0, tzinfo=UTC),
    )
    db = _FakeDb({GetCapture: [], PostCapture: [], GeneratedSiteCrawlerPayload: [payload], SearchIndexWorkItem: []})

    result = enqueue_missing_capture_search_index_work_items(
        db,
        limit=10,
        now=datetime(2026, 5, 24, 12, 5, tzinfo=UTC),
    )

    assert result["enqueued_work_item_count"] == 1
    row = db.added[0]
    assert row.capture_kind == "site_payload"
    assert row.capture_id == 81
    assert result["repair_profiles"][0]["capture_kind"] == "site_payload"
    assert result["repair_profiles"][0]["capture_id"] == 81


def test_rebuild_capture_search_documents_persists_get_capture_document() -> None:
    from webarchiver.search.indexing import rebuild_capture_search_documents

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/thread/1",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(
        id=4,
        original_url="https://example.com/source",
        last_http_status=None,
        last_error_kind=None,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/99.html",
        content_hash="a" * 64,
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [url], GetArtifact: [artifact]})
    storage = _FakeStorage({"get-artifacts/99.html": b"<html>needle phrase</html>"})

    result = rebuild_capture_search_documents(db, storage=storage, limit=10)

    assert result == {"indexed_count": 1, "limit": 10}
    assert len(db.added) == 1
    indexed = db.added[0]
    assert isinstance(indexed, CaptureSearchDocument)
    assert indexed.capture_kind == "get"
    assert indexed.capture_id == 7
    assert indexed.original_url == "https://example.com/source"
    assert "needle phrase" in indexed.document
    assert indexed.indexed_fields_json["response_body"] == "needle phrase"
    assert indexed.content_hash == "a" * 64
    assert db.flushed is True


def test_rebuild_generated_site_crawler_payload_search_documents_indexes_useful_payload_preview() -> None:
    from webarchiver.search.indexing import rebuild_generated_site_crawler_payload_search_documents

    created_at = datetime(2026, 5, 24, 9, 0, tzinfo=UTC)
    payload = SimpleNamespace(
        id=81,
        site_crawler_id=41,
        generated_run_id=30,
        script_id=12,
        source_capture_kind="get",
        source_capture_id=7,
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/payload.json",
        payload_digest="sha256:" + ("b" * 64),
        payload_size_bytes=128,
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        near_duplicate_decision=None,
        schema_version="schema-1",
        selector_version="selector-1",
        provenance_json={
            "field_evidence": {
                "profile": "generated-site-crawler-field-evidence-minimized-v1",
                "fields": [
                    {
                        "field_name": "title",
                        "evidence_source_bucket": "json_ld",
                        "value_digest_prefix": "digest-only",
                        "raw_value_returned": False,
                    }
                ],
                "raw_field_values_returned": False,
            }
        },
        created_at=created_at,
    )
    source_capture = SimpleNamespace(
        id=7,
        url_id=4,
        final_url="https://example.com/article/7",
        is_deleted=False,
    )
    db = _FakeDb({GeneratedSiteCrawlerPayload: [payload], GetCapture: [source_capture]})
    storage = _FakeStorage(
        {
            "generated-site-crawler-payloads/crawler-41/aa/payload.json": (
                b'{"title":"useful needle title","author":"Ada"}'
            )
        }
    )

    result = rebuild_generated_site_crawler_payload_search_documents(db, storage=storage, limit=10)

    assert result["profile"] == "generated-site-crawler-useful-payload-search-index-refresh-v1"
    assert result["indexed_count"] == 1
    assert result["search_document_kind"] == "site_payload"
    indexed = db.added[0]
    assert isinstance(indexed, CaptureSearchDocument)
    assert indexed.capture_kind == "site_payload"
    assert indexed.capture_id == 81
    assert indexed.url_id == 4
    assert indexed.final_url == "https://example.com/article/7"
    assert "useful needle title" in indexed.document
    assert indexed.indexed_fields_json["schema_version"] == "schema-1"
    assert indexed.indexed_fields_json["selector_version"] == "selector-1"
    assert indexed.indexed_fields_json["field_evidence_summary"] == {
        "profile": "generated-site-crawler-field-evidence-search-summary-v1",
        "field_names": ["title"],
        "evidence_source_buckets": ["json_ld"],
        "raw_field_values_indexed": False,
    }
    assert "digest-only" not in indexed.document
    assert indexed.content_hash == "b" * 64
    assert db.flushed is True


def test_rebuild_search_documents_refreshes_captures_and_generated_site_payloads() -> None:
    from webarchiver.search.indexing import rebuild_search_documents

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/thread/1",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source", last_http_status=None, last_error_kind=None)
    artifact = SimpleNamespace(id=99, storage_path="get-artifacts/99.html", content_hash="a" * 64)
    payload = SimpleNamespace(
        id=81,
        source_capture_kind=None,
        source_capture_id=None,
        payload_storage_key="generated-site-crawler-payloads/crawler-41/aa/payload.json",
        payload_digest="sha256:" + ("b" * 64),
        payload_content_type="application/json",
        payload_kind="ai_useful_payload",
        payload_role="primary",
        storage_decision="stored",
        decision_reason="stored_single_primary_payload",
        near_duplicate_decision=None,
        schema_version=None,
        selector_version=None,
        provenance_json=None,
        created_at=captured_at,
    )
    db = _FakeDb(
        {
            GetCapture: [get_capture],
            PostCapture: [],
            Url: [url],
            TopicFrontierState: [],
            GetArtifact: [artifact],
            GeneratedSiteCrawlerPayload: [payload],
            CaptureSearchDocument: [],
        }
    )
    storage = _FakeStorage(
        {
            "get-artifacts/99.html": b"<html>capture needle phrase</html>",
            "generated-site-crawler-payloads/crawler-41/aa/payload.json": b'{"summary":"payload needle phrase"}',
        }
    )

    result = rebuild_search_documents(db, storage=storage, limit=10)

    assert result["profile"] == "webarchiver-search-document-refresh-v1"
    assert result["indexed_count"] == 2
    assert result["capture_indexed_count"] == 1
    assert result["site_payload_indexed_count"] == 1
    assert result["document_kinds"] == ["get", "post", "site_payload"]
    assert [row.capture_kind for row in db.added] == ["get", "site_payload"]


def test_capture_rows_for_indexing_prioritizes_unindexed_rows_before_recent_refresh(monkeypatch) -> None:
    from webarchiver.search import indexing as indexing_module

    unindexed_get = SimpleNamespace(id=1)
    recent_get = SimpleNamespace(id=2)
    duplicate_recent_get = SimpleNamespace(id=1)
    unindexed_post = SimpleNamespace(id=3)
    recent_post = SimpleNamespace(id=4)
    db = object()

    def fake_unindexed_rows(query_db: object, model: type, kind: str, *, limit: int) -> list[object]:
        assert query_db is db
        if kind == "get":
            assert model is GetCapture
            return [unindexed_get]
        assert kind == "post"
        assert model is PostCapture
        return [unindexed_post]

    def fake_recent_rows(query_db: object, model: type, *, limit: int) -> list[object]:
        assert query_db is db
        if model is GetCapture:
            return [duplicate_recent_get, recent_get]
        assert model is PostCapture
        return [recent_post]

    monkeypatch.setattr(indexing_module, "_unindexed_capture_rows", fake_unindexed_rows)
    monkeypatch.setattr(indexing_module, "_recent_capture_rows_by_model", fake_recent_rows)

    result = indexing_module._capture_rows_for_indexing(db, limit=2)

    assert result == [
        (unindexed_get, "get"),
        (recent_get, "get"),
        (unindexed_post, "post"),
        (recent_post, "post"),
    ]


def test_rebuild_capture_search_documents_indexes_readable_text_without_obvious_template_noise() -> None:
    from webarchiver.search.indexing import rebuild_capture_search_documents

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/article",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(
        id=4,
        original_url="https://example.com/source",
        last_http_status=None,
        last_error_kind=None,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/99.html",
        content_hash="a" * 64,
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [url], GetArtifact: [artifact]})
    storage = _FakeStorage(
        {
            "get-artifacts/99.html": (
                b"<html><head><title>Template title</title><script>track()</script></head>"
                b"<body><header>Site navigation</header><nav>Home About</nav>"
                b"<main><h1>Article headline</h1><p>Needle article body with enough focused prose "
                b"to look useful for indexed search, trial acceptance review, and future derived "
                b"text corpus checks.</p><p>A second paragraph keeps natural language evidence "
                b"separate from the surrounding site template.</p></main>"
                b"<footer>Copyright footer</footer></body></html>"
            )
        }
    )

    rebuild_capture_search_documents(db, storage=storage, limit=10)

    indexed = db.added[0]
    assert indexed.indexed_fields_json["response_body"] == (
        "Article headline Needle article body with enough focused prose to look useful for indexed search, "
        "trial acceptance review, and future derived text corpus checks. A second paragraph keeps natural "
        "language evidence separate from the surrounding site template."
    )
    readable_text_extraction = indexed.indexed_fields_json["readable_text_extraction"]
    assert readable_text_extraction == {
        **READABLE_TEXT_EXTRACTION_DESCRIPTOR,
        "readability_signal": {
            "version": "2026-05-20.1",
            "is_probably_readable": True,
            "text_length": 257,
            "paragraph_count": 2,
            "content_block_count": 3,
            "score": 233,
            "template_noise_text_length": 43,
            "template_noise_ratio": 0.143,
            "useful_text_signature": {
                "profile": "dragnet-inspired-readable-content-signature-v1",
                "algorithm": "sha256",
                "source": "readable_text_preview",
                "text_length": 257,
                "digest": "4b0ad49b84cee237d1f80081e2b97f437315f93472d1f4f94d87cf795044d002",
            },
            "near_duplicate_signature": {
                "profile": "simhash-inspired-readable-near-duplicate-signature-v1",
                "algorithm": "simhash64-token-frequency",
                "source": "readable_text_preview",
                "hash_bits": 64,
                "token_count": 37,
                "unique_token_count": 36,
                "fingerprint_hex": "209f1a198cc28dbb",
                "hamming_distance_from": None,
                "limitations": [
                    "near_duplicate_evidence_only",
                    "not_exact_content_hash",
                    "not_deduplication_decision",
                ],
            },
            "text_block_density_profile": {
                "profile": "boilerpipe-inspired-readable-text-block-density-v1",
                "source": "readability_signal.content_blocks",
                "algorithm": "shallow-text-block-length-and-token-density",
                "content_block_count": 3,
                "candidate_content_block_count": 2,
                "template_noise_block_count": 3,
                "short_block_count": 1,
                "average_block_text_length": 85.0,
                "average_block_word_count": 12.333,
                "max_block_text_length": 144,
                "candidate_block_digest_prefixes": [
                    "a2f0903a3e04a00c",
                    "50437e0d282ce068",
                ],
                "limitations": [
                    "block_density_evidence_only",
                    "not_trained_boilerplate_classifier",
                    "raw_block_text_not_returned",
                ],
            },
            "derived_metadata": {
                "document_title": "Template title",
                "leading_heading": "Article headline",
            },
        },
    }
    assert "Site navigation" not in indexed.document
    assert "Copyright footer" not in indexed.document
    assert "track()" not in indexed.document


def test_rebuild_capture_search_documents_skips_attribute_marked_template_noise() -> None:
    from webarchiver.search.indexing import rebuild_capture_search_documents

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/article",
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/article")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/99.html",
        content_hash="h" * 64,
        is_deleted=False,
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [url], GetArtifact: [artifact]})
    storage = _FakeStorage(
        {
            "get-artifacts/99.html": (
                b"<html><body><aside class='related-links'>Related link cluster</aside>"
                b"<main><article><h1>Useful headline</h1><p>Useful body.</p></article></main>"
                b"<div id='comments'>Reader comments</div></body></html>"
            )
        }
    )

    rebuild_capture_search_documents(db, storage=storage, limit=10)

    indexed = db.added[0]
    assert indexed.indexed_fields_json["response_body"] == "Useful headline Useful body."
    assert "Related link cluster" not in indexed.document
    assert "Reader comments" not in indexed.document


def test_rebuild_capture_search_documents_indexes_topic_relevance_metadata() -> None:
    from webarchiver.search.indexing import rebuild_capture_search_documents

    captured_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=7,
        url_id=4,
        artifact_id=99,
        final_url="https://example.com/thread/1",
        http_status=200,
        status=SimpleNamespace(value="completed"),
        finished_at=captured_at,
        is_deleted=False,
    )
    url = SimpleNamespace(
        id=4,
        original_url="https://example.com/source",
        last_http_status=None,
        last_error_kind=None,
    )
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/99.html",
        content_hash="a" * 64,
    )
    frontier_state = SimpleNamespace(
        url_id=4,
        topic_score=82,
        uncertainty_score=18,
        priority_score=70,
        score_breakdown_json={
            "scorer_version": "topic-link-scorer-v2",
            "source": "topic_frontier_projection",
        },
    )
    db = _FakeDb(
        {
            GetCapture: [get_capture],
            PostCapture: [],
            Url: [url],
            GetArtifact: [artifact],
            TopicFrontierState: [frontier_state],
        }
    )
    storage = _FakeStorage({"get-artifacts/99.html": b"<html>needle phrase</html>"})

    rebuild_capture_search_documents(db, storage=storage, limit=10)

    indexed = db.added[0]
    assert indexed.indexed_fields_json["topic_relevance"] == {
        "topic_score": 82,
        "uncertainty_score": 18,
        "priority_score": 70,
        "scorer_version": "topic-link-scorer-v2",
        "source": "topic_frontier_projection",
    }
    assert "82" in indexed.document
    assert "topic-link-scorer-v2" in indexed.document
