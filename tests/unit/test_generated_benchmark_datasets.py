from __future__ import annotations

from types import SimpleNamespace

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
