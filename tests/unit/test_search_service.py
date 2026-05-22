from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from webarchiver.db.models import CaptureSearchDocument, GetArtifact, GetCapture, PostCapture, Url
from webarchiver.search.query import SearchFilters
from webarchiver.search.service import search_captures, summarize_search_facets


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


class _FakeArtifactStorage:
    def __init__(self, payloads_by_key: dict[str, bytes]) -> None:
        self._payloads_by_key = payloads_by_key
        self.requested_keys: list[str] = []

    def get_bytes(self, key: str) -> bytes:
        self.requested_keys.append(key)
        return self._payloads_by_key[key]


def test_search_captures_uses_real_capture_columns_without_error_message() -> None:
    captured_at = datetime(2026, 5, 11, tzinfo=UTC)
    get_capture = SimpleNamespace(
        id=11,
        url_id=7,
        final_url="https://example.com/thread/1",
        finished_at=captured_at,
        http_status=200,
        status=SimpleNamespace(value="completed"),
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: []})

    result = search_captures(db, "thread")

    assert result == [
        {
            "capture_id": 11,
            "capture_kind": "get",
            "captured_at": "2026-05-11T00:00:00+00:00",
            "final_url": "https://example.com/thread/1",
            "http_status": 200,
            "original_url": None,
            "last_http_status": None,
            "last_error_kind": None,
            "matched_fields": ["final_url"],
            "rank": 100,
            "rank_diagnostics": {
                "matched_fields": [{"field": "final_url", "weight": 100}],
                "field_score": 100,
                "topic_bonus": 0,
                "total_rank": 100,
            },
            "snippet": "https://example.com/thread/1",
        }
    ]


def test_search_captures_prefers_indexed_documents_when_available() -> None:
    captured_at = datetime(2026, 5, 11, tzinfo=UTC)
    indexed_row = SimpleNamespace(
        capture_id=21,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/indexed",
        original_url="https://example.com/source",
        http_status=200,
        document="https://example.com/indexed\nneedle phrase",
        indexed_fields_json={
            "final_url": "https://example.com/indexed",
            "response_body": "needle phrase",
        },
    )
    db = _FakeDb({CaptureSearchDocument: [indexed_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "needle")

    assert result == [
        {
            "capture_id": 21,
            "capture_kind": "get",
            "captured_at": "2026-05-11T00:00:00+00:00",
            "final_url": "https://example.com/indexed",
            "http_status": 200,
            "original_url": "https://example.com/source",
            "last_http_status": None,
            "last_error_kind": None,
            "matched_fields": ["response_body"],
            "rank": 10,
            "rank_diagnostics": {
                "matched_fields": [{"field": "response_body", "weight": 10}],
                "field_score": 10,
                "topic_bonus": 0,
                "total_rank": 10,
            },
            "snippet": "needle phrase",
            "snippet_diagnostics": {
                "source_field": "response_body",
                "matched_terms": ["needle"],
                "term_field_matches": [{"term": "needle", "fields": ["response_body"]}],
            },
            "search_source": "index",
        }
    ]


def test_summarize_search_facets_counts_archive_search_dimensions() -> None:
    items = [
        {
            "capture_kind": "get",
            "http_status": 200,
            "matched_fields": ["final_url", "readable_text"],
            "search_source": "index",
            "language": "en-US",
            "readability_status": "probably_readable",
        },
        {
            "capture_kind": "post",
            "http_status": 200,
            "matched_fields": ["readable_text"],
            "search_source": "index",
            "language": "zh-Hans",
            "readability_status": "not_probably_readable",
        },
        {
            "capture_kind": "get",
            "http_status": None,
            "matched_fields": [],
        },
    ]

    assert summarize_search_facets(items) == {
        "capture_kind": [
            {"value": "get", "count": 2},
            {"value": "post", "count": 1},
        ],
        "http_status": [
            {"value": "200", "count": 2},
            {"value": "unknown", "count": 1},
        ],
        "matched_fields": [
            {"value": "readable_text", "count": 2},
            {"value": "final_url", "count": 1},
        ],
        "search_source": [
            {"value": "index", "count": 2},
            {"value": "fallback", "count": 1},
        ],
        "language": [
            {"value": "en-US", "count": 1},
            {"value": "unknown", "count": 1},
            {"value": "zh-Hans", "count": 1},
        ],
        "readability_status": [
            {"value": "not_probably_readable", "count": 1},
            {"value": "probably_readable", "count": 1},
            {"value": "unknown", "count": 1},
        ],
    }


def test_search_captures_exposes_indexed_language_metadata() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    indexed_row = SimpleNamespace(
        capture_id=45,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/language",
        original_url="https://example.com/reports/language",
        http_status=200,
        document="language metadata field report",
        indexed_fields_json={
            "readable_text": "language metadata field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "derived_metadata": {
                        "language": "en-US",
                    }
                }
            },
        },
    )
    db = _FakeDb({CaptureSearchDocument: [indexed_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "metadata")

    assert result[0]["language"] == "en-US"


def test_search_captures_filters_indexed_results_by_language_case_insensitively() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    english_row = SimpleNamespace(
        capture_id=46,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/english",
        original_url="https://example.com/reports/english",
        http_status=200,
        document="language metadata field report",
        indexed_fields_json={
            "readable_text": "language metadata field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "derived_metadata": {
                        "language": "en-US",
                    }
                }
            },
        },
    )
    chinese_row = SimpleNamespace(
        capture_id=47,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/chinese",
        original_url="https://example.com/reports/chinese",
        http_status=200,
        document="language metadata field report",
        indexed_fields_json={
            "readable_text": "language metadata field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "derived_metadata": {
                        "language": "zh-Hans",
                    }
                }
            },
        },
    )
    db = _FakeDb({CaptureSearchDocument: [english_row, chinese_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "metadata", filters=SearchFilters(language="en-us"))

    assert [item["capture_id"] for item in result] == [46]
    assert result[0]["language"] == "en-US"


def test_search_captures_exposes_and_filters_indexed_readability_status() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    readable_row = SimpleNamespace(
        capture_id=48,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/readable",
        original_url="https://example.com/reports/readable",
        http_status=200,
        document="readability quality field report",
        indexed_fields_json={
            "readable_text": "readability quality field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 180,
                    "template_noise_ratio": 0.125,
                }
            },
        },
    )
    noisy_row = SimpleNamespace(
        capture_id=49,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/noisy",
        original_url="https://example.com/reports/noisy",
        http_status=200,
        document="readability quality field report",
        indexed_fields_json={
            "readable_text": "readability quality field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": False,
                    "score": 8,
                    "template_noise_ratio": 0.9,
                }
            },
        },
    )
    db = _FakeDb({CaptureSearchDocument: [readable_row, noisy_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "quality", filters=SearchFilters(readability_status="probably_readable"))

    assert [item["capture_id"] for item in result] == [48]
    assert result[0]["readability_status"] == "probably_readable"
    assert result[0]["readability_score"] == 180
    assert result[0]["template_noise_ratio"] == 0.125


def test_search_captures_filters_indexed_results_by_max_template_noise_ratio() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    low_noise_row = SimpleNamespace(
        capture_id=50,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/low-noise",
        original_url="https://example.com/reports/low-noise",
        http_status=200,
        document="template noise field report",
        indexed_fields_json={
            "readable_text": "template noise field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 160,
                    "template_noise_ratio": 0.2,
                }
            },
        },
    )
    high_noise_row = SimpleNamespace(
        capture_id=51,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/high-noise",
        original_url="https://example.com/reports/high-noise",
        http_status=200,
        document="template noise field report",
        indexed_fields_json={
            "readable_text": "template noise field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": False,
                    "score": 10,
                    "template_noise_ratio": 0.8,
                }
            },
        },
    )
    db = _FakeDb({CaptureSearchDocument: [low_noise_row, high_noise_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "template", filters=SearchFilters(max_template_noise_ratio=0.25))

    assert [item["capture_id"] for item in result] == [50]
    assert result[0]["template_noise_ratio"] == 0.2


def test_search_captures_filters_indexed_results_by_min_readability_score() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    high_score_row = SimpleNamespace(
        capture_id=52,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/high-score",
        original_url="https://example.com/reports/high-score",
        http_status=200,
        document="readability score field report",
        indexed_fields_json={
            "readable_text": "readability score field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": True,
                    "score": 180,
                    "template_noise_ratio": 0.1,
                }
            },
        },
    )
    low_score_row = SimpleNamespace(
        capture_id=53,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reports/low-score",
        original_url="https://example.com/reports/low-score",
        http_status=200,
        document="readability score field report",
        indexed_fields_json={
            "readable_text": "readability score field report",
            "readable_text_extraction": {
                "readability_signal": {
                    "is_probably_readable": False,
                    "score": 40,
                    "template_noise_ratio": 0.1,
                }
            },
        },
    )
    db = _FakeDb({CaptureSearchDocument: [high_score_row, low_score_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "score", filters=SearchFilters(min_readability_score=100))

    assert [item["capture_id"] for item in result] == [52]
    assert result[0]["readability_score"] == 180


def test_search_captures_ranks_indexed_url_matches_above_newer_body_matches() -> None:
    body_captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    url_captured_at = datetime(2026, 5, 10, tzinfo=UTC)
    body_match = SimpleNamespace(
        capture_id=31,
        capture_kind="get",
        captured_at=body_captured_at,
        final_url="https://example.com/articles/body",
        original_url="https://example.com/articles/body",
        http_status=200,
        document="https://example.com/articles/body\nneedle appears in body",
        indexed_fields_json={
            "final_url": "https://example.com/articles/body",
            "response_body": "needle appears in body",
        },
    )
    url_match = SimpleNamespace(
        capture_id=32,
        capture_kind="get",
        captured_at=url_captured_at,
        final_url="https://example.com/needle",
        original_url="https://example.com/needle",
        http_status=200,
        document="https://example.com/needle\nbody without query",
        indexed_fields_json={
            "final_url": "https://example.com/needle",
            "response_body": "body without query",
        },
    )
    db = _FakeDb({CaptureSearchDocument: [body_match, url_match], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "needle")

    assert [item["capture_id"] for item in result] == [32, 31]
    assert [item["rank"] for item in result] == [100, 10]
    assert result[0]["matched_fields"] == ["final_url"]


def test_search_captures_matches_multi_term_query_across_indexed_fields() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    indexed_row = SimpleNamespace(
        capture_id=41,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reviews/solar-kit",
        original_url="https://example.com/reviews/solar-kit",
        http_status=200,
        document="portable solar kit review\nbattery runtime test",
        indexed_fields_json={
            "readable_text": "portable solar kit review",
            "structured_fields": {"title": "battery runtime test"},
        },
    )
    partial_match = SimpleNamespace(
        capture_id=42,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reviews/solar-only",
        original_url="https://example.com/reviews/solar-only",
        http_status=200,
        document="portable solar kit review",
        indexed_fields_json={
            "readable_text": "portable solar kit review",
        },
    )
    db = _FakeDb({CaptureSearchDocument: [indexed_row, partial_match], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "solar battery")

    assert [item["capture_id"] for item in result] == [41]
    assert result[0]["matched_fields"] == ["readable_text", "structured_fields.title"]
    assert result[0]["rank"] == 90
    assert result[0]["snippet"] == "portable solar kit review"
    assert result[0]["snippet_diagnostics"] == {
        "source_field": "readable_text",
        "matched_terms": ["solar"],
        "term_field_matches": [
            {"term": "solar", "fields": ["readable_text"]},
            {"term": "battery", "fields": ["structured_fields.title"]},
        ],
    }


def test_search_captures_builds_indexed_snippet_around_analyzed_term_when_phrase_is_absent() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    indexed_row = SimpleNamespace(
        capture_id=44,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reviews/fielded",
        original_url="https://example.com/reviews/fielded",
        http_status=200,
        document=f"{'x' * 120} solar kit review\nbattery runtime test",
        indexed_fields_json={
            "readable_text": f"{'x' * 120} solar kit review",
            "structured_fields": {"title": "battery runtime test"},
        },
    )
    db = _FakeDb({CaptureSearchDocument: [indexed_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "solar battery")

    assert [item["capture_id"] for item in result] == [44]
    assert result[0]["snippet"].startswith("...")
    assert "solar kit review" in result[0]["snippet"]
    assert result[0]["snippet_diagnostics"] == {
        "source_field": "readable_text",
        "matched_terms": ["solar"],
        "term_field_matches": [
            {"term": "solar", "fields": ["readable_text"]},
            {"term": "battery", "fields": ["structured_fields.title"]},
        ],
    }


def test_search_captures_does_not_treat_punctuation_only_query_as_match_all() -> None:
    captured_at = datetime(2026, 5, 12, tzinfo=UTC)
    indexed_row = SimpleNamespace(
        capture_id=43,
        capture_kind="get",
        captured_at=captured_at,
        final_url="https://example.com/reviews/solar-kit",
        original_url="https://example.com/reviews/solar-kit",
        http_status=200,
        document="portable solar kit review",
        indexed_fields_json={"readable_text": "portable solar kit review"},
    )
    db = _FakeDb({CaptureSearchDocument: [indexed_row], GetCapture: [], PostCapture: [], Url: []})

    result = search_captures(db, "!!!")

    assert result == []


def test_search_captures_matches_text_from_stored_response_artifact(monkeypatch) -> None:
    get_capture = SimpleNamespace(
        id=13,
        url_id=9,
        artifact_id=31,
        final_url="https://example.com/thread/3",
        finished_at=None,
        http_status=200,
        status=SimpleNamespace(value="completed"),
    )
    artifact = SimpleNamespace(
        id=31,
        storage_path="get-artifacts/31.html",
    )
    storage = _FakeArtifactStorage({"get-artifacts/31.html": b"<html><body>needle phrase</body></html>"})
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [], GetArtifact: [artifact]})
    monkeypatch.setattr(
        "webarchiver.search.service.build_artifact_storage",
        lambda: storage,
        raising=False,
    )

    result = search_captures(db, "needle phrase")

    assert storage.requested_keys == ["get-artifacts/31.html"]
    assert result == [
        {
            "capture_id": 13,
            "capture_kind": "get",
            "captured_at": None,
            "final_url": "https://example.com/thread/3",
            "http_status": 200,
            "original_url": None,
            "last_http_status": None,
            "last_error_kind": None,
            "matched_fields": ["response_body"],
            "rank": 10,
            "rank_diagnostics": {
                "matched_fields": [{"field": "response_body", "weight": 10}],
                "field_score": 10,
                "topic_bonus": 0,
                "total_rank": 10,
            },
            "snippet": "<html><body>needle phrase</body></html>",
        }
    ]


def test_search_captures_ranks_fallback_url_matches_above_newer_body_matches(monkeypatch) -> None:
    body_match = SimpleNamespace(
        id=33,
        url_id=None,
        artifact_id=43,
        final_url="https://example.com/articles/body",
        finished_at=datetime(2026, 5, 12, tzinfo=UTC),
        http_status=200,
        status=SimpleNamespace(value="completed"),
    )
    url_match = SimpleNamespace(
        id=34,
        url_id=None,
        final_url="https://example.com/needle",
        finished_at=datetime(2026, 5, 10, tzinfo=UTC),
        http_status=200,
        status=SimpleNamespace(value="completed"),
    )
    artifact = SimpleNamespace(
        id=43,
        storage_path="get-artifacts/43.html",
    )
    storage = _FakeArtifactStorage({"get-artifacts/43.html": b"<html><body>needle body</body></html>"})
    db = _FakeDb({GetCapture: [body_match, url_match], PostCapture: [], Url: [], GetArtifact: [artifact]})
    monkeypatch.setattr(
        "webarchiver.search.service.build_artifact_storage",
        lambda: storage,
        raising=False,
    )

    result = search_captures(db, "needle")

    assert [item["capture_id"] for item in result] == [34, 33]
    assert [item["rank"] for item in result] == [100, 10]
    assert result[0]["matched_fields"] == ["final_url"]


def test_search_captures_can_match_url_execution_error_state() -> None:
    get_capture = SimpleNamespace(
        id=12,
        url_id=8,
        final_url=None,
        finished_at=None,
        http_status=None,
        status=SimpleNamespace(value="failed"),
    )
    url = SimpleNamespace(
        id=8,
        original_url="https://example.com/timeout",
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [url]})

    result = search_captures(db, "timeout")

    assert result == [
        {
            "capture_id": 12,
            "capture_kind": "get",
            "captured_at": None,
            "final_url": None,
            "http_status": None,
            "original_url": "https://example.com/timeout",
            "last_http_status": 503,
            "last_error_kind": "TimeoutError",
            "matched_fields": ["original_url", "last_error_kind"],
            "rank": 170,
            "rank_diagnostics": {
                "matched_fields": [
                    {"field": "original_url", "weight": 90},
                    {"field": "last_error_kind", "weight": 80},
                ],
                "field_score": 170,
                "topic_bonus": 0,
                "total_rank": 170,
            },
            "snippet": "https://example.com/timeout",
        }
    ]


def test_search_captures_returns_bounded_snippet_around_response_body_match(monkeypatch) -> None:
    get_capture = SimpleNamespace(
        id=14,
        url_id=10,
        artifact_id=32,
        final_url="https://example.com/archive",
        finished_at=None,
        http_status=200,
        status=SimpleNamespace(value="completed"),
    )
    artifact = SimpleNamespace(
        id=32,
        storage_path="get-artifacts/32.html",
    )
    body = ("x" * 120) + "needle phrase" + ("y" * 120)
    storage = _FakeArtifactStorage({"get-artifacts/32.html": body.encode("utf-8")})
    db = _FakeDb({GetCapture: [get_capture], PostCapture: [], Url: [], GetArtifact: [artifact]})
    monkeypatch.setattr(
        "webarchiver.search.service.build_artifact_storage",
        lambda: storage,
        raising=False,
    )

    result = search_captures(db, "needle phrase")

    assert result[0]["matched_fields"] == ["response_body"]
    assert result[0]["rank"] == 10
    assert result[0]["snippet"].startswith("...")
    assert "needle phrase" in result[0]["snippet"]
    assert result[0]["snippet"].endswith("...")
    assert len(result[0]["snippet"]) < len(body)
