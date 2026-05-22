from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from webarchiver.db.models import CaptureSearchDocument, GetCapture, PostCapture, Url
from webarchiver.search.indexing import build_capture_search_document
from webarchiver.search.query import SearchFilters
from webarchiver.search.service import search_captures


class _FakeQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def filter(self, *args: object) -> "_FakeQuery":
        return self

    def order_by(self, *args: object) -> "_FakeQuery":
        return self

    def limit(self, value: int) -> "_FakeQuery":
        return self

    def all(self) -> list[object]:
        return self._rows


class _FakeDb:
    def __init__(self, rows_by_model: dict[type, list[object]]) -> None:
        self._rows_by_model = rows_by_model

    def query(self, model: type) -> _FakeQuery:
        return _FakeQuery(self._rows_by_model.get(model, []))


def test_build_capture_search_document_v2_payload_keeps_readable_structured_topic_and_script_metadata() -> None:
    captured_at = datetime(2026, 5, 16, 10, 15, tzinfo=UTC)

    result = build_capture_search_document(
        capture_kind="get",
        capture_id=101,
        url_id=202,
        captured_at=captured_at,
        final_url="https://example.com/posts/101",
        original_url="https://example.com/source",
        http_status=200,
        fields={"status": "completed", "response_body": "<nav>menu</nav><main>ignored html</main>"},
        readable_text="Solar charger review with battery test results.",
        structured_fields={"title": "Solar charger review", "price": "$49", "rating": 4.7},
        topics={"portable-solar": 0.91, "gardening": 0.12},
        script_version="example-site@2026-05-16",
        content_hash="f" * 64,
    )

    assert result["document"] == "\n".join(
        [
            "https://example.com/posts/101",
            "https://example.com/source",
            "200",
            "completed",
            "<nav>menu</nav><main>ignored html</main>",
            "Solar charger review with battery test results.",
            "Solar charger review",
            "$49",
            "4.7",
            "portable-solar",
            "gardening",
            "example-site@2026-05-16",
            "product",
            "0.4",
            "['structured_product_fields']",
            "2026-05-18.1",
        ]
    )
    assert result["indexed_fields_json"]["readable_text"] == "Solar charger review with battery test results."
    assert result["indexed_fields_json"]["structured_fields"] == {
        "title": "Solar charger review",
        "price": "$49",
        "rating": 4.7,
    }
    assert result["indexed_fields_json"]["topics"] == {"portable-solar": 0.91, "gardening": 0.12}
    assert result["indexed_fields_json"]["script_version"] == "example-site@2026-05-16"
    assert result["indexed_fields_json"]["page_type_classification"] == {
        "page_type": "product",
        "confidence": 0.4,
        "matched_signals": ["structured_product_fields"],
        "classifier_version": "2026-05-18.1",
    }


def test_search_captures_filters_by_capture_url_script_and_deduplicates_content_hash() -> None:
    captured_at = datetime(2026, 5, 16, 10, tzinfo=UTC)
    duplicate_hash = "a" * 64
    older_duplicate = _indexed_row(
        capture_id=1,
        captured_at=captured_at - timedelta(hours=1),
        final_url="https://example.com/old",
        original_url="https://example.com/source",
        content_hash=duplicate_hash,
        indexed_fields_json={
            "readable_text": "portable solar kit review with battery charts",
            "structured_fields": {"title": "Solar kit", "author": "Ada"},
            "topics": {"portable-solar": 0.9},
            "script_version": "example-site@v2",
        },
    )
    newer_duplicate = _indexed_row(
        capture_id=2,
        captured_at=captured_at,
        final_url="https://example.com/new",
        original_url="https://example.com/source",
        content_hash=duplicate_hash,
        indexed_fields_json={
            "readable_text": "portable solar kit review with updated battery charts",
            "structured_fields": {"title": "Solar kit updated", "author": "Ada"},
            "topics": {"portable-solar": 0.95},
            "script_version": "example-site@v2",
        },
    )
    other_script = _indexed_row(
        capture_id=3,
        captured_at=captured_at,
        final_url="https://example.com/other-script",
        original_url="https://example.com/source",
        content_hash="b" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review",
            "structured_fields": {"title": "Solar kit"},
            "topics": {"portable-solar": 0.8},
            "script_version": "example-site@v1",
        },
    )
    wrong_url = _indexed_row(
        capture_id=4,
        captured_at=captured_at,
        final_url="https://other.example.com/post",
        original_url="https://other.example.com/source",
        content_hash="c" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review",
            "structured_fields": {"title": "Solar kit"},
            "topics": {"portable-solar": 0.8},
            "script_version": "example-site@v2",
        },
    )
    db = _FakeDb(
        {
            CaptureSearchDocument: [older_duplicate, newer_duplicate, other_script, wrong_url],
            GetCapture: [],
            PostCapture: [],
            Url: [],
        }
    )

    result = search_captures(
        db,
        "solar",
        filters=SearchFilters(
            url_contains="https://example.com/",
            script_version="example-site@v2",
            capture_kind="get",
        ),
        topic="portable-solar",
        deduplicate=True,
    )

    assert [item["capture_id"] for item in result] == [2]
    assert result[0]["matched_fields"] == ["readable_text", "structured_fields.title"]
    assert result[0]["rank_diagnostics"] == {
        "matched_fields": [
            {"field": "readable_text", "weight": 20},
            {"field": "structured_fields.title", "weight": 70},
        ],
        "field_score": 90,
        "topic_bonus": 95,
        "total_rank": 185,
    }
    assert result[0]["deduplication"] == {
        "content_hash": duplicate_hash,
        "kept": True,
        "dropped_count": 1,
        "dropped_duplicates": [
            {
                "capture_id": 1,
                "capture_kind": "get",
                "rank": 180,
            }
        ],
    }
    assert result[0]["rank"] > 100
    assert result[0]["topic"] == "portable-solar"
    assert result[0]["topic_score"] == 0.95
    assert result[0]["script_version"] == "example-site@v2"
    assert "solar kit review" in result[0]["snippet"]


def test_search_captures_deduplicates_by_useful_text_signature_before_raw_content_hash() -> None:
    captured_at = datetime(2026, 5, 19, 8, tzinfo=UTC)
    older_template_variant = _indexed_row(
        capture_id=10,
        captured_at=captured_at - timedelta(hours=1),
        final_url="https://example.com/article-old",
        original_url="https://example.com/source",
        content_hash="a" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review with the same useful body",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 150,
                    "template_noise_ratio": 0.12,
                    "useful_text_signature": {
                        "profile": "dragnet-inspired-readable-content-signature-v1",
                        "algorithm": "sha256",
                        "source": "readable_text_preview",
                        "digest": "d" * 64,
                    },
                }
            },
        },
    )
    newer_template_variant = _indexed_row(
        capture_id=11,
        captured_at=captured_at,
        final_url="https://example.com/article-new",
        original_url="https://example.com/source",
        content_hash="b" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review with the same useful body",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 150,
                    "template_noise_ratio": 0.09,
                    "useful_text_signature": {
                        "profile": "dragnet-inspired-readable-content-signature-v1",
                        "algorithm": "sha256",
                        "source": "readable_text_preview",
                        "digest": "d" * 64,
                    },
                }
            },
        },
    )
    different_article = _indexed_row(
        capture_id=12,
        captured_at=captured_at - timedelta(hours=2),
        final_url="https://example.com/article-other",
        original_url="https://example.com/source",
        content_hash="c" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review with different body evidence",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 120,
                    "template_noise_ratio": 0.08,
                    "useful_text_signature": {
                        "profile": "dragnet-inspired-readable-content-signature-v1",
                        "algorithm": "sha256",
                        "source": "readable_text_preview",
                        "digest": "e" * 64,
                    },
                }
            },
        },
    )
    db = _FakeDb(
        {
            CaptureSearchDocument: [older_template_variant, newer_template_variant, different_article],
            GetCapture: [],
            PostCapture: [],
            Url: [],
        }
    )

    result = search_captures(db, "solar", deduplicate=True)

    assert [item["capture_id"] for item in result] == [11, 12]
    assert result[0]["deduplication"] == {
        "content_hash": "b" * 64,
        "useful_text_signature": "d" * 64,
        "kept": True,
        "dropped_count": 1,
        "dropped_duplicates": [
            {
                "capture_id": 10,
                "capture_kind": "get",
                "rank": 20,
            }
        ],
    }


def test_search_captures_deduplicates_mixed_old_and_new_index_rows_by_content_hash() -> None:
    captured_at = datetime(2026, 5, 19, 8, tzinfo=UTC)
    new_index_row = _indexed_row(
        capture_id=20,
        captured_at=captured_at,
        final_url="https://example.com/new-index-row",
        original_url="https://example.com/source",
        content_hash="a" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review with useful extracted body",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 130,
                    "template_noise_ratio": 0.1,
                    "useful_text_signature": {
                        "profile": "dragnet-inspired-readable-content-signature-v1",
                        "algorithm": "sha256",
                        "source": "readable_text_preview",
                        "digest": "d" * 64,
                    },
                }
            },
        },
    )
    old_index_row = _indexed_row(
        capture_id=19,
        captured_at=captured_at - timedelta(hours=1),
        final_url="https://example.com/old-index-row",
        original_url="https://example.com/source",
        content_hash="a" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review with useful extracted body",
        },
    )
    db = _FakeDb(
        {
            CaptureSearchDocument: [new_index_row, old_index_row],
            GetCapture: [],
            PostCapture: [],
            Url: [],
        }
    )

    result = search_captures(db, "solar", deduplicate=True)

    assert [item["capture_id"] for item in result] == [20]
    assert result[0]["deduplication"] == {
        "content_hash": "a" * 64,
        "useful_text_signature": "d" * 64,
        "kept": True,
        "dropped_count": 1,
        "dropped_duplicates": [
            {
                "capture_id": 19,
                "capture_kind": "get",
                "rank": 20,
            }
        ],
    }


def test_search_captures_exposes_near_duplicate_signature_as_evidence_only() -> None:
    captured_at = datetime(2026, 5, 20, 8, tzinfo=UTC)
    row = _indexed_row(
        capture_id=30,
        captured_at=captured_at,
        final_url="https://example.com/near-duplicate",
        original_url="https://example.com/source",
        content_hash="f" * 64,
        indexed_fields_json={
            "readable_text": "portable solar kit review with useful extracted body",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 130,
                    "template_noise_ratio": 0.1,
                    "near_duplicate_signature": {
                        "profile": "simhash-inspired-readable-near-duplicate-signature-v1",
                        "algorithm": "simhash64-token-frequency",
                        "source": "readable_text_preview",
                        "hash_bits": 64,
                        "token_count": 8,
                        "fingerprint_hex": "0123456789abcdef",
                        "limitations": [
                            "near_duplicate_evidence_only",
                            "not_exact_content_hash",
                            "not_deduplication_decision",
                        ],
                    },
                }
            },
        },
    )
    db = _FakeDb({CaptureSearchDocument: [row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "solar", deduplicate=True)

    assert result[0]["near_duplicate_signature"] == "0123456789abcdef"
    assert "deduplication" not in result[0]


def test_search_captures_keeps_fts_hits_when_terms_are_indexed_but_not_fully_stored() -> None:
    captured_at = datetime(2026, 5, 19, 8, tzinfo=UTC)
    row = _indexed_row(
        capture_id=5,
        captured_at=captured_at,
        final_url="https://example.com/long",
        original_url="https://example.com/source",
        content_hash="d" * 64,
        indexed_fields_json={
            "response_body": "lead paragraph only",
            "search_document_storage": {
                "profile": "tantivy-inspired-indexed-vs-stored-text-v1",
                "stored_text_truncated": True,
                "indexed_but_not_fully_stored_fields": [
                    {"field": "response_body", "original_chars": 12000, "stored_chars": 8192}
                ],
            },
        },
    )
    row.document = "lead paragraph only"
    db = _FakeDb({CaptureSearchDocument: [row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "tailneedle")

    assert [item["capture_id"] for item in result] == [5]
    assert result[0]["matched_fields"] == ["document"]
    assert result[0]["snippet"] == "lead paragraph only"
    assert result[0]["snippet_diagnostics"] == {
        "source_field": "document",
        "matched_terms": [],
        "term_field_matches": [],
        "stored_text_truncated": True,
    }


def _indexed_row(
    *,
    capture_id: int,
    captured_at: datetime,
    final_url: str,
    original_url: str,
    content_hash: str,
    indexed_fields_json: dict[str, object],
) -> SimpleNamespace:
    document = "\n".join(_flatten_text_values(indexed_fields_json))
    return SimpleNamespace(
        capture_id=capture_id,
        capture_kind="get",
        captured_at=captured_at,
        final_url=final_url,
        original_url=original_url,
        http_status=200,
        content_hash=content_hash,
        document=document,
        indexed_fields_json=indexed_fields_json,
    )


def _flatten_text_values(value: object) -> list[str]:
    if isinstance(value, dict):
        return [part for item in value.values() for part in _flatten_text_values(item)]
    if value is None:
        return []
    return [str(value)]
