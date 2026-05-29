import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import CaptureSearchDocument, GeneratedSiteCrawlerPayload, GetArtifact, GetCapture, PostCapture, TopicFrontierState, Url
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
