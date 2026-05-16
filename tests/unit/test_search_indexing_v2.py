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
