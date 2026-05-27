from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.generated_benchmarks import (
    GeneratedScriptBenchmarkDatasetService,
    record_generated_script_benchmark_dataset,
    score_evaluation_against_benchmark_cases,
    serialize_generated_script_benchmark_dataset,
)


class _FakeDb:
    def __init__(self) -> None:
        self.added = []
        self.flushed = False

    def add(self, row) -> None:
        row.id = len(self.added) + 1
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True


def _digest_prefix(value: str) -> str:
    return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:16]


def _real_sqlalchemy_session_with_forbidden_query(monkeypatch: pytest.MonkeyPatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()

    def _forbidden_query(*_args, **_kwargs):
        raise AssertionError("removed benchmark dataset tables should not be queried for real sessions")

    monkeypatch.setattr(db, "query", _forbidden_query)
    return db


def test_record_generated_script_benchmark_dataset_persists_reusable_urls() -> None:
    db = _FakeDb()

    dataset = record_generated_script_benchmark_dataset(
        db,
        name="example articles",
        apex_domain="example.com",
        description="Representative article URLs",
        source="operator",
        urls=[
            {"url": "https://example.com/article/1", "expected_capture_kind": "get", "metadata": {"kind": "article"}},
            "https://example.com/article/2",
        ],
        metadata={"sample_set": "articles"},
    )

    assert db.flushed is True
    assert db.added[0] is dataset
    assert dataset.name == "example articles"
    assert dataset.apex_domain == "example.com"
    assert dataset.source == "operator"
    assert dataset.metadata_json == {"sample_set": "articles"}
    assert db.added[1].dataset_id == dataset.id
    assert db.added[1].url == "https://example.com/article/1"
    assert db.added[1].expected_capture_kind == "get"
    assert db.added[1].metadata_json == {"kind": "article"}
    assert db.added[2].url == "https://example.com/article/2"


def test_record_generated_script_benchmark_dataset_rejects_empty_url_set() -> None:
    db = _FakeDb()

    try:
        record_generated_script_benchmark_dataset(
            db,
            name="empty",
            urls=[" ", {"url": ""}],
        )
    except ValueError as exc:
        assert str(exc) == "benchmark dataset urls must include at least one non-empty URL"
    else:
        raise AssertionError("expected ValueError")

    assert db.added == []


def test_record_generated_script_benchmark_dataset_rejects_non_string_object_url_values() -> None:
    db = _FakeDb()

    try:
        record_generated_script_benchmark_dataset(
            db,
            name="bad",
            urls=[{"url": 9}],
        )
    except ValueError as exc:
        assert str(exc) == "benchmark dataset urls must contain string url values"
    else:
        raise AssertionError("expected ValueError")

    assert db.added == []


def test_record_generated_script_benchmark_dataset_rejects_non_string_scalar_url_values() -> None:
    db = _FakeDb()

    try:
        record_generated_script_benchmark_dataset(
            db,
            name="bad",
            urls=[9],
        )
    except ValueError as exc:
        assert str(exc) == "benchmark dataset urls must contain strings or objects with string url"
    else:
        raise AssertionError("expected ValueError")

    assert db.added == []


def test_record_generated_script_benchmark_dataset_skips_removed_tables_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)

    result = record_generated_script_benchmark_dataset(
        db,
        name="example articles",
        apex_domain="example.com",
        urls=[
            {"url": "https://example.com/article/1", "expected_capture_kind": "get"},
            "https://example.com/article/2",
        ],
    )

    assert result["profile"] == "generated-script-benchmark-dataset-removed-v1"
    assert result["status"] == "removed"
    assert result["record_status"] == "not_persisted_removed_ledger"
    assert result["removed_tables"] == ["generated_script_benchmark_datasets", "generated_script_benchmark_urls"]
    assert result["removed_ledger_table_query"] is False
    assert result["input_url_count"] == 2
    assert result["urls"] == []


def test_serialize_generated_script_benchmark_dataset_includes_urls() -> None:
    dataset = SimpleNamespace(
        id=7,
        name="example articles",
        description=None,
        apex_domain="example.com",
        source="operator",
        metadata_json={"sample_set": "articles"},
        created_at=None,
    )
    rows = [
        SimpleNamespace(
            id=11,
            dataset_id=7,
            url="https://example.com/article/1",
            expected_capture_kind="get",
            metadata_json={"kind": "article"},
            created_at=None,
        )
    ]

    assert serialize_generated_script_benchmark_dataset(dataset, urls=rows) == {
        "id": 7,
        "name": "example articles",
        "description": None,
        "apex_domain": "example.com",
        "source": "operator",
        "metadata": {"sample_set": "articles"},
        "urls": [
            {
                "id": 11,
                "dataset_id": 7,
                "url": "https://example.com/article/1",
                "expected_capture_kind": "get",
                "metadata": {"kind": "article"},
                "created_at": None,
            }
        ],
        "created_at": None,
    }


def test_generated_script_benchmark_dataset_service_returns_dataset_urls_in_order() -> None:
    rows = [
        SimpleNamespace(url="https://example.com/article/1", expected_capture_kind="get", metadata_json={"kind": "article"}),
        SimpleNamespace(url="https://example.com/article/2", expected_capture_kind=None, metadata_json=None),
    ]
    query = SimpleNamespace(
        filter=lambda *_args: SimpleNamespace(order_by=lambda *_args: SimpleNamespace(all=lambda: rows))
    )
    db = SimpleNamespace(query=lambda _model: query)

    service = GeneratedScriptBenchmarkDatasetService()

    assert service.get_dataset_urls(db, dataset_id=7) == [
        "https://example.com/article/1",
        "https://example.com/article/2",
    ]
    assert service.get_dataset_cases(db, dataset_id=7) == [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"kind": "article"},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": None,
            "metadata": None,
        },
    ]


def test_generated_script_benchmark_dataset_service_fails_closed_for_removed_real_session_tables(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    service = GeneratedScriptBenchmarkDatasetService()

    created = service.create_dataset(
        db,
        name="example articles",
        urls=["https://example.com/article/1"],
    )
    assert created["status"] == "removed"
    assert created["removed_ledger_table_query"] is False

    with pytest.raises(ValueError, match="benchmark dataset tables were removed"):
        service.get_dataset_urls(db, dataset_id=7)
    with pytest.raises(ValueError, match="benchmark dataset tables were removed"):
        service.get_dataset_cases(db, dataset_id=7)


def test_score_evaluation_against_benchmark_cases_overrides_acceptance_on_expectation_failure() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {"capture_kind": "post", "capture_id": 11},
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {"capture_kind": "get", "capture_id": 12},
            },
        ],
    }
    cases = [
        {"url": "https://example.com/article/1", "expected_capture_kind": "get", "metadata": {"kind": "article"}},
        {"url": "https://example.com/article/2", "expected_capture_kind": "get", "metadata": None},
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["acceptance"] == {"status": "needs_review", "reason": "benchmark_expectations_failed"}
    assert scored["trial_results"][0]["benchmark_expectation"] == {
        "expected_capture_kind": "get",
        "actual_capture_kind": "post",
        "passed": False,
        "metadata": {"kind": "article"},
    }
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is True


def test_score_evaluation_against_benchmark_cases_scores_expected_structured_fields() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "fields": {
                        "title": "Expected title",
                        "author": "Ada",
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "fields": {
                        "title": "Wrong title",
                        "author": "Ada",
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"expected_fields": {"title": "Expected title", "author": "Ada"}},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"expected_fields": {"title": "Expected title", "author": "Ada"}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["field_expectations"] == [
        {"field": "title", "expected": "Expected title", "actual": "Expected title", "passed": True},
        {"field": "author", "expected": "Ada", "actual": "Ada", "passed": True},
    ]
    assert scored["trial_results"][0]["benchmark_expectation"]["passed"] is True
    assert scored["trial_results"][1]["benchmark_expectation"]["field_expectations"] == [
        {"field": "title", "expected": "Expected title", "actual": "Wrong title", "passed": False},
        {"field": "author", "expected": "Ada", "actual": "Ada", "passed": True},
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False


def test_score_evaluation_against_benchmark_cases_adds_compact_example_expectations_without_raw_values() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 1,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {"capture_kind": "post", "fields": {"title": "Wrong title"}},
            }
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {
                "wanted_examples": [
                    {"field": "title", "value": "Private launch title must not leak"},
                    {"field": "body", "text": "Private article paragraph must not leak"},
                ],
                "negative_examples": [
                    {"field": "body", "value": "Private footer boilerplate must not leak"},
                ],
                "field_examples": {"author": ["Private Author must not leak"]},
            },
        }
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    example_expectations = scored["trial_results"][0]["benchmark_expectation"]["example_expectations"]
    assert example_expectations == {
        "profile": "autoscraper-inspired-benchmark-example-expectations-v1",
        "source": "benchmark_case.metadata",
        "wanted_example_count": 2,
        "negative_example_count": 1,
        "field_example_count": 1,
        "field_count": 3,
        "fields": ["author", "body", "title"],
        "wanted_example_profiles": [
            {
                "field": "title",
                "digest_prefix": _digest_prefix("Private launch title must not leak"),
                "source": "wanted_examples",
            },
            {
                "field": "body",
                "digest_prefix": _digest_prefix("Private article paragraph must not leak"),
                "source": "wanted_examples",
            },
        ],
        "negative_example_profiles": [
            {
                "field": "body",
                "digest_prefix": _digest_prefix("Private footer boilerplate must not leak"),
                "source": "negative_examples",
            }
        ],
        "field_example_profiles": [
            {
                "field": "author",
                "digest_prefix": _digest_prefix("Private Author must not leak"),
                "source": "field_examples",
            }
        ],
        "limitations": [
            "compact_example_fingerprints_only",
            "not_raw_example_values",
            "not_selector_model",
        ],
    }
    compact_payload = json.dumps(example_expectations)
    assert "Private launch title" not in compact_payload
    assert "Private article paragraph" not in compact_payload
    assert "Private footer boilerplate" not in compact_payload
    assert "Private Author" not in compact_payload


def test_score_evaluation_against_benchmark_cases_scores_extraction_schema_field_presence() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "structured_fields": {
                        "title": "Expected title",
                        "author": "Ada",
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "structured_fields": {
                        "title": "Expected title",
                        "author": "",
                    },
                },
            },
        ],
    }
    extraction_schema = {
        "record_type": "article",
        "fields": [
            {"name": "title", "field_type": "string", "required": True},
            {"name": "author", "field_type": "string"},
        ],
        "key_fields": ["title", "author"],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"extraction_schema": extraction_schema},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"extraction_schema": extraction_schema},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["schema_field_expectations"] == [
        {"field": "title", "required": True, "actual": "Expected title", "passed": True},
        {"field": "author", "required": False, "actual": "Ada", "passed": True},
    ]
    assert scored["trial_results"][0]["benchmark_expectation"]["passed"] is True
    assert scored["trial_results"][1]["benchmark_expectation"]["schema_field_expectations"] == [
        {"field": "title", "required": True, "actual": "Expected title", "passed": True},
        {"field": "author", "required": False, "actual": "", "passed": False},
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False


def test_score_evaluation_against_benchmark_cases_scores_schema_field_confidence_and_provenance() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 1,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "fields": {
                        "title": "Expected title",
                        "author": "Ada",
                    },
                    "field_confidences": {
                        "title": 0.92,
                        "author": 0.4,
                    },
                    "field_provenance": {
                        "title": "article h1",
                        "author": "",
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {
                "extraction_schema": {
                    "record_type": "article",
                    "fields": [
                        {
                            "name": "title",
                            "field_type": "string",
                            "required": True,
                            "confidence_threshold": 0.9,
                            "provenance_selector": "article h1",
                        },
                        {
                            "name": "author",
                            "field_type": "string",
                            "required": True,
                            "confidence_threshold": 0.8,
                            "provenance_selector": ".byline",
                        },
                    ],
                },
            },
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 1,
        "passed": 0,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["schema_field_expectations"] == [
        {
            "field": "title",
            "required": True,
            "actual": "Expected title",
            "confidence_threshold": 0.9,
            "actual_confidence": 0.92,
            "confidence_passed": True,
            "provenance_selector": "article h1",
            "actual_provenance": "article h1",
            "provenance_passed": True,
            "passed": True,
        },
        {
            "field": "author",
            "required": True,
            "actual": "Ada",
            "confidence_threshold": 0.8,
            "actual_confidence": 0.4,
            "confidence_passed": False,
            "provenance_selector": ".byline",
            "actual_provenance": "",
            "provenance_passed": False,
            "passed": False,
        },
    ]


def test_score_evaluation_against_benchmark_cases_scores_quality_expectations() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "fields": {
                        "title": "Expected title",
                        "author": "Ada",
                        "summary": "",
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "structured_fields": {
                        "title": "Expected title",
                        "author": "",
                        "summary": [],
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_non_empty_structured_fields": 2}},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_non_empty_structured_fields": 2}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["acceptance"] == {"status": "needs_review", "reason": "benchmark_expectations_failed"}
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "min_non_empty_structured_fields",
            "expected": 2,
            "actual": 2,
            "passed": True,
        }
    ]
    assert scored["trial_results"][0]["benchmark_expectation"]["passed"] is True
    assert scored["trial_results"][1]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "min_non_empty_structured_fields",
            "expected": 2,
            "actual": 1,
            "passed": False,
        }
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False


def test_score_evaluation_against_benchmark_cases_scores_saved_record_quality_expectation() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "saved_records": [
                        {"title": "Expected title", "price": "$1"},
                        {"title": "Another item", "price": "$2"},
                    ],
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "saved_information_summary": {"saved_record_count": 1},
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_saved_record_count": 2}},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_saved_record_count": 2}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["acceptance"] == {"status": "needs_review", "reason": "benchmark_expectations_failed"}
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "min_saved_record_count",
            "expected": 2,
            "actual": 2,
            "passed": True,
        }
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "min_saved_record_count",
            "expected": 2,
            "actual": 1,
            "passed": False,
        }
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False


def test_score_evaluation_against_benchmark_cases_scores_browser_trace_quality_expectations() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "browser_action_trace": {
                        "steps": [
                            {"tool_name": "browser.navigate", "target": "https://example.com/article/1"},
                            {"tool_name": "browser.click", "target": "role=button[name='More']"},
                        ]
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "browser_action_trace": {"steps": [{"tool_name": "browser.navigate"}]},
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_browser_trace_steps": 2}},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_browser_trace_steps": 2}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {"metric": "min_browser_trace_steps", "expected": 2, "actual": 2, "passed": True}
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["quality_expectations"] == [
        {"metric": "min_browser_trace_steps", "expected": 2, "actual": 1, "passed": False}
    ]


def test_score_evaluation_against_benchmark_cases_scores_readability_quality_expectations() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "readable_text_extraction": {
                        "readability_signal": {
                            "is_probably_readable": True,
                            "score": 180,
                            "text_length": 220,
                            "paragraph_count": 2,
                            "content_block_count": 3,
                        }
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "readability_signal": {
                        "is_probably_readable": False,
                        "score": 42,
                        "text_length": 70,
                        "paragraph_count": 0,
                        "content_block_count": 1,
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {
                "quality_expectations": {
                    "require_probably_readable": True,
                    "min_readability_score": 100,
                }
            },
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {
                "quality_expectations": {
                    "require_probably_readable": True,
                    "min_readability_score": 100,
                }
            },
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["acceptance"] == {"status": "needs_review", "reason": "benchmark_expectations_failed"}
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "require_probably_readable",
            "expected": True,
            "actual": True,
            "passed": True,
        },
        {
            "metric": "min_readability_score",
            "expected": 100,
            "actual": 180,
            "passed": True,
        },
    ]
    assert scored["trial_results"][0]["benchmark_expectation"]["passed"] is True
    assert scored["trial_results"][1]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "require_probably_readable",
            "expected": True,
            "actual": False,
            "passed": False,
        },
        {
            "metric": "min_readability_score",
            "expected": 100,
            "actual": 42,
            "passed": False,
        },
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False


def test_score_evaluation_against_benchmark_cases_scores_template_noise_ratio_quality_expectation() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "readable_text_extraction": {
                        "readability_signal": {
                            "is_probably_readable": True,
                            "score": 180,
                            "template_noise_ratio": 0.12,
                        }
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "readability_signal": {
                        "is_probably_readable": True,
                        "score": 160,
                        "template_noise_ratio": 0.67,
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"max_template_noise_ratio": 0.25}},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"max_template_noise_ratio": 0.25}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "max_template_noise_ratio",
            "expected": 0.25,
            "actual": 0.12,
            "passed": True,
        }
    ]
    assert scored["trial_results"][0]["benchmark_expectation"]["passed"] is True
    assert scored["trial_results"][1]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "max_template_noise_ratio",
            "expected": 0.25,
            "actual": 0.67,
            "passed": False,
        }
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False


def test_score_evaluation_against_benchmark_cases_scores_candidate_content_block_quality_expectation() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "readability_signal": {
                        "text_block_density_profile": {
                            "profile": "boilerpipe-inspired-readable-text-block-density-v1",
                            "candidate_content_block_count": 3,
                        }
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "readability_signal": {
                        "text_block_density_profile": {
                            "profile": "boilerpipe-inspired-readable-text-block-density-v1",
                            "candidate_content_block_count": 1,
                        }
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_candidate_content_blocks": 2}},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"min_candidate_content_blocks": 2}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "min_candidate_content_blocks",
            "expected": 2,
            "actual": 3,
            "passed": True,
        }
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "min_candidate_content_blocks",
            "expected": 2,
            "actual": 1,
            "passed": False,
        }
    ]


def test_score_evaluation_against_benchmark_cases_scores_expected_useful_text_digest_quality_expectation() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "readable_text_extraction": {
                        "readability_signal": {
                            "is_probably_readable": True,
                            "useful_text_signature": {
                                "profile": "dragnet-inspired-readable-content-signature-v1",
                                "algorithm": "sha256",
                                "digest": "expected-digest",
                            },
                        }
                    },
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "readability_signal": {
                        "is_probably_readable": True,
                        "useful_text_signature": {
                            "profile": "dragnet-inspired-readable-content-signature-v1",
                            "algorithm": "sha256",
                            "digest": "wrong-digest",
                        },
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"expected_useful_text_digest": "expected-digest"}},
        },
        {
            "url": "https://example.com/article/2",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"expected_useful_text_digest": "expected-digest"}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["acceptance"] == {"status": "needs_review", "reason": "benchmark_expectations_failed"}
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "expected_useful_text_digest",
            "expected": "expected-digest",
            "actual": "expected-digest",
            "passed": True,
        }
    ]
    assert scored["trial_results"][0]["benchmark_expectation"]["passed"] is True
    assert scored["trial_results"][1]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "expected_useful_text_digest",
            "expected": "expected-digest",
            "actual": "wrong-digest",
            "passed": False,
        }
    ]
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False


def test_score_evaluation_against_benchmark_cases_fails_expected_useful_text_digest_when_signature_missing() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 1,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "readability_signal": {
                        "is_probably_readable": True,
                        "score": 180,
                    },
                },
            },
        ],
    }
    cases = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"quality_expectations": {"expected_useful_text_digest": "expected-digest"}},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 1,
        "passed": 0,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["quality_expectations"] == [
        {
            "metric": "expected_useful_text_digest",
            "expected": "expected-digest",
            "actual": None,
            "passed": False,
        }
    ]


def test_score_evaluation_against_benchmark_cases_scores_site_structure_expectations() -> None:
    evaluation = {
        "stage": "evaluate",
        "successful_trials": 2,
        "failed_trials": 0,
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "trial_results": [
            {
                "url": "https://example.com/thread/1",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 11,
                    "site_structure": {
                        "dom": {"max_depth": 5, "link_count": 3, "form_count": 0},
                        "repeated_blocks": [{"selector_hint": ".post", "count": 2}],
                        "pagination": {"has_next_link": True},
                        "auth_wall": {"risk_flags": []},
                        "content_hints": {"has_article": True, "has_time": True},
                    },
                },
            },
            {
                "url": "https://example.com/thread/2",
                "success": True,
                "result": {
                    "capture_kind": "get",
                    "capture_id": 12,
                    "site_structure_summary": {
                        "dom": {"max_depth": 2, "link_count": 1, "form_count": 0},
                        "repeated_block_count": 0,
                        "has_pagination": False,
                        "has_auth_wall": False,
                        "content_hints": {"has_article": False, "has_time": False},
                    },
                },
            },
        ],
    }
    expectations = {
        "min_dom_depth": 4,
        "min_link_count": 2,
        "min_repeated_block_count": 1,
        "has_pagination": True,
        "has_auth_wall": False,
        "has_article": True,
        "has_time": True,
    }
    cases = [
        {
            "url": "https://example.com/thread/1",
            "expected_capture_kind": "get",
            "metadata": {"site_structure_expectations": expectations},
        },
        {
            "url": "https://example.com/thread/2",
            "expected_capture_kind": "get",
            "metadata": {"site_structure_expectations": expectations},
        },
    ]

    scored = score_evaluation_against_benchmark_cases(evaluation, cases)

    assert scored["benchmark_score"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }
    assert scored["trial_results"][0]["benchmark_expectation"]["site_structure_expectations"] == [
        {"metric": "min_dom_depth", "expected": 4, "actual": 5, "passed": True},
        {"metric": "min_link_count", "expected": 2, "actual": 3, "passed": True},
        {"metric": "min_repeated_block_count", "expected": 1, "actual": 1, "passed": True},
        {"metric": "has_pagination", "expected": True, "actual": True, "passed": True},
        {"metric": "has_auth_wall", "expected": False, "actual": False, "passed": True},
        {"metric": "has_article", "expected": True, "actual": True, "passed": True},
        {"metric": "has_time", "expected": True, "actual": True, "passed": True},
    ]
    assert scored["trial_results"][0]["benchmark_expectation"]["passed"] is True
    assert scored["trial_results"][1]["benchmark_expectation"]["site_structure_expectations"][0] == {
        "metric": "min_dom_depth",
        "expected": 4,
        "actual": 2,
        "passed": False,
    }
    assert scored["trial_results"][1]["benchmark_expectation"]["passed"] is False
