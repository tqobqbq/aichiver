from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import webarchiver.application.generated_runs as generated_runs_module
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    CrawlerScript,
    GeneratedCrawlerAutomationRequest,
    GeneratedScriptRun,
)
from webarchiver.application.generated_runs import (
    GeneratedScriptRunService,
    record_generated_script_run,
    serialize_generated_script_run,
    serialize_generated_script_run_summary,
)


class _FakeDb:
    def __init__(self) -> None:
        self.added = []
        self.flushed = False

    def add(self, row) -> None:
        row.id = 77
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True


def _real_sqlalchemy_session_with_forbidden_query(monkeypatch: pytest.MonkeyPatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    factory = sessionmaker(bind=engine, future=True)
    db = factory()

    def _forbidden_query(*_args, **_kwargs):
        raise AssertionError("removed compatibility ledger query should be skipped for real sessions")

    monkeypatch.setattr(db, "query", _forbidden_query)
    return db


class _GeneratedDeploymentQuery:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def with_for_update(self):
        return self

    def limit(self, limit: int):
        return SimpleNamespace(all=lambda: self.rows[:limit])


class _GeneratedDeploymentDb:
    def __init__(self, rows_by_model: dict[object, list[object]]) -> None:
        self.rows_by_model = rows_by_model
        self.queries: list[object] = []

    def query(self, model):
        self.queries.append(model)
        return _GeneratedDeploymentQuery(self.rows_by_model.get(model, []))


class _GeneratedAutomationRequestQuery:
    def __init__(self, rows: list[object], filters: list[object]) -> None:
        self.rows = rows
        self.filters = filters
        self._id: int | None = None
        self._run_key: str | None = None
        self._request_status: str | None = None
        self._automation_kind: str | None = None
        self._automation_status: str | None = None
        self._claim_expires_before = None

    def filter(self, expression):
        self.filters.append(expression)
        right = getattr(expression, "right", None)
        value = getattr(right, "value", None)
        left = getattr(expression, "left", None)
        field_name = getattr(left, "key", None)
        operator_name = getattr(getattr(expression, "operator", None), "__name__", "")
        if field_name == "id":
            self._id = value
        elif field_name == "request_status":
            self._request_status = tuple(value) if operator_name == "in_op" and isinstance(value, list) else value
        elif field_name == "automation_kind":
            self._automation_kind = value
        elif field_name == "automation_status":
            self._automation_status = value
        elif field_name == "claim_expires_at" and operator_name in {"lt", "le"}:
            self._claim_expires_before = value
        else:
            self._run_key = value
        return self

    def order_by(self, *_args):
        return self

    def with_for_update(self, **_kwargs):
        return self

    def limit(self, limit: int):
        return SimpleNamespace(all=lambda: self.all()[:limit])

    def all(self):
        rows = self.rows
        if self._request_status is not None:
            if isinstance(self._request_status, tuple):
                rows = [row for row in rows if getattr(row, "request_status", None) in self._request_status]
            else:
                rows = [row for row in rows if getattr(row, "request_status", None) == self._request_status]
        if self._automation_kind is not None:
            rows = [row for row in rows if getattr(row, "automation_kind", None) == self._automation_kind]
        if self._automation_status is not None:
            rows = [row for row in rows if getattr(row, "automation_status", None) == self._automation_status]
        if self._claim_expires_before is not None:
            rows = [
                row
                for row in rows
                if getattr(row, "claim_expires_at", None) is not None
                and getattr(row, "claim_expires_at") < self._claim_expires_before
            ]
        return rows

    def one_or_none(self):
        for row in self.rows:
            if self._id is not None and getattr(row, "id", None) == self._id:
                return row
            if getattr(row, "run_key", None) == self._run_key:
                return row
        return None


class _GeneratedAutomationRequestDb(_GeneratedDeploymentDb):
    def __init__(self, rows_by_model: dict[object, list[object]]) -> None:
        super().__init__(rows_by_model)
        self.added: list[object] = []
        self.committed = False
        self.filters: list[object] = []

    def query(self, model):
        self.queries.append(model)
        rows = self.rows_by_model.get(model, [])
        if model is GeneratedCrawlerAutomationRequest:
            return _GeneratedAutomationRequestQuery(rows, self.filters)
        return _GeneratedDeploymentQuery(rows)

    def add(self, row) -> None:
        row.id = 800 + len(self.added)
        self.added.append(row)
        self.rows_by_model.setdefault(GeneratedCrawlerAutomationRequest, []).append(row)

    def commit(self) -> None:
        self.committed = True


def test_record_generated_script_run_persists_auditable_evidence() -> None:
    db = _FakeDb()

    run = record_generated_script_run(
        db,
        script_id=12,
        samples=[{"url": "https://example.com/article/1"}],
        profile={
            "stage": "profile",
            "lineage": {"model": "gpt-5.5"},
            "prompt": {
                "key": "webarchiver.site_profile",
                "version": "2026-05-11.1",
                "stage": "profile",
                "schema_name": "webarchiver_site_profile",
                "instructions": "profile prompt",
                "response_schema": {"type": "object"},
            },
        },
        generation={
            "stage": "generate",
            "script_name": "generated_example",
            "prompt": {
                "key": "webarchiver.script_generation_plan",
                "version": "2026-05-11.1",
                "stage": "generate",
                "schema_name": "webarchiver_script_generation_plan",
                "instructions": "generate prompt",
                "response_schema": {"type": "object"},
            },
        },
        evaluation={
            "stage": "evaluate",
            "acceptance": {"status": "needs_review", "reason": "mixed_trial_results"},
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {"capture_id": 101, "capture_kind": "get"},
                },
                {
                    "url": "https://example.com/article/2",
                    "success": False,
                    "error_kind": "RuntimeError",
                    "error": "boom",
                },
            ],
        },
        registration={"script_id": 12, "status": "trial"},
        provider="claude",
        pipeline_stage="evaluate",
        acceptance={"status": "needs_review", "reason": "mixed_trial_results"},
        lineage={
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "api_key": "must-not-persist",
            "openai_api_key": "must-not-persist",
            "session_token": "must-not-persist",
        },
    )

    assert db.flushed is True
    assert db.added[0] is run
    assert run.id == 77
    assert run.script_id == 12
    assert run.provider == "claude"
    assert run.pipeline_stage == "evaluate"
    assert run.acceptance_status == "needs_review"
    assert run.acceptance_reason == "mixed_trial_results"
    assert run.model == "gpt-5.5"
    assert run.provider_id == "codex_local"
    assert run.provider_name == "codex-local"
    assert run.base_url == "https://codex-compatible.example/v1"
    assert run.wire_api == "responses"
    assert run.samples_json == [{"url": "https://example.com/article/1"}]
    assert run.profile_json["stage"] == "profile"
    assert run.generation_json["script_name"] == "generated_example"
    assert run.evaluation_json["stage"] == "evaluate"
    assert "api_key" not in run.lineage_json
    assert "openai_api_key" not in run.lineage_json
    assert "session_token" not in run.lineage_json

    assert db.added == [run]
    serialized = serialize_generated_script_run(run)
    assert serialized["benchmarks"][0]["run_id"] == 77
    assert serialized["benchmarks"][0]["trial_index"] == 0
    assert serialized["benchmarks"][0]["url"] == "https://example.com/article/1"
    assert serialized["benchmarks"][0]["success"] is True
    assert serialized["benchmarks"][0]["capture_id"] == 101
    assert serialized["benchmarks"][0]["capture_kind"] == "get"
    assert serialized["benchmarks"][1]["trial_index"] == 1
    assert serialized["benchmarks"][1]["url"] == "https://example.com/article/2"
    assert serialized["benchmarks"][1]["success"] is False
    assert serialized["benchmarks"][1]["error_kind"] == "RuntimeError"
    assert serialized["benchmarks"][1]["error"] == "boom"
    assert serialized["prompts"][0]["run_id"] == 77
    assert serialized["prompts"][0]["stage"] == "profile"
    assert serialized["prompts"][0]["prompt_key"] == "webarchiver.site_profile"
    assert serialized["prompts"][0]["prompt_version"] == "2026-05-11.1"
    assert serialized["prompts"][0]["schema_name"] == "webarchiver_site_profile"
    assert serialized["prompts"][0]["instructions"] == "profile prompt"
    assert serialized["prompts"][0]["response_schema"] == {"type": "object"}
    assert serialized["prompts"][1]["stage"] == "generate"
    assert serialized["prompts"][1]["prompt_key"] == "webarchiver.script_generation_plan"


def test_record_generated_script_run_normalizes_raw_like_benchmark_error_kind_column() -> None:
    db = _FakeDb()
    raw_error_kind = "https://secret.example/private/article RuntimeError stack must-not-copy"

    record_generated_script_run(
        db,
        script_id=12,
        samples=[{"url": "https://example.com/article/1"}],
        profile={"stage": "profile"},
        generation={"stage": "generate", "script_name": "generated_example"},
        evaluation={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://secret.example/private/article",
                    "success": False,
                    "error_kind": raw_error_kind,
                    "error": "must-not-copy",
                }
            ],
        },
        registration={"script_id": 12, "status": "trial"},
        provider="claude",
        pipeline_stage="evaluate",
        acceptance={"status": "needs_review", "reason": "trial_failed"},
        lineage={},
    )

    run = db.added[0]
    serialized = serialize_generated_script_run(run)
    assert len(serialized["benchmarks"]) == 1
    assert serialized["benchmarks"][0]["error_kind"] == "runtime_error"
    assert serialized["benchmarks"][0]["result"]["error_kind"] == raw_error_kind


def test_record_generated_script_run_persists_sample_summaries_and_prompt_evidence_once() -> None:
    db = _FakeDb()
    sample_summary = {
        "stage": "summarize_page",
        "summary": "A launch announcement.",
        "content_type": "article",
        "language": "en",
        "topics": ["launch"],
        "risk_flags": [],
        "confidence": 0.82,
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "stage": "summarize_page",
            "schema_name": "webarchiver_page_summary",
            "instructions": "summarize prompt",
            "response_schema": {"type": "object"},
        },
    }

    run = record_generated_script_run(
        db,
        script_id=12,
        samples=[{"url": "https://example.com/article/1"}],
        sample_summaries=[sample_summary, dict(sample_summary)],
        profile={"stage": "profile"},
        generation={"stage": "generate", "script_name": "generated_example"},
        evaluation={"stage": "evaluate"},
        registration={"script_id": 12, "status": "trial"},
        provider="claude",
        pipeline_stage="evaluate",
        acceptance=None,
        lineage={"model": "gpt-5.5"},
    )

    assert run.sample_summaries_json == [sample_summary, sample_summary]
    assert db.added == [run]
    serialized = serialize_generated_script_run(run)
    assert len(serialized["prompts"]) == 1
    assert serialized["prompts"][0]["stage"] == "summarize_page"
    assert serialized["prompts"][0]["prompt_key"] == "webarchiver.page_summary"
    assert serialized["prompts"][0]["schema_name"] == "webarchiver_page_summary"


def test_serialize_generated_script_run_includes_sample_summaries_when_present() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[{"url": "https://example.com/article/1"}],
        sample_summaries_json=[{"summary": "A launch announcement."}],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={"stage": "evaluate"},
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    assert result["sample_summaries"] == [{"summary": "A launch announcement."}]


def test_serialize_generated_script_run_includes_site_structure_summary() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[
            {
                "url": "https://example.com/thread/1",
                "site_structure": {
                    "schema_version": "2026-05-12.1",
                    "source": "html",
                    "dom": {
                        "max_depth": 5,
                        "link_count": 3,
                        "image_count": 1,
                        "form_count": 1,
                    },
                    "repeated_blocks": [{"selector_hint": ".post", "count": 2}],
                    "pagination": {"has_next_link": True},
                    "auth_wall": {"password_field": True, "risk_flags": ["password_field"]},
                    "content_hints": {"has_article": True, "has_time": True},
                },
            }
        ],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={"stage": "evaluate"},
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    assert result["site_structure_summary"] == {
        "sample_count": 1,
        "sources": ["html"],
        "schema_versions": ["2026-05-12.1"],
        "dom": {
            "max_depth": 5,
            "link_count": 3,
            "image_count": 1,
            "form_count": 1,
        },
        "repeated_block_count": 1,
        "has_pagination": True,
        "has_auth_wall": True,
        "content_hints": {"has_article": True, "has_time": True},
    }


def test_serialize_generated_script_run_includes_benchmark_score_summary() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[{"url": "https://example.com/article/1"}],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "benchmark_score": {
                "total": 2,
                "passed": 1,
                "failed": 1,
                "status": "needs_review",
                "reason": "benchmark_expectations_failed",
            },
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    assert result["benchmark_score_summary"] == {
        "total": 2,
        "passed": 1,
        "failed": 1,
        "pass_rate": 0.5,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }


def test_serialize_generated_script_run_includes_benchmark_quality_summary() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": "max_template_noise_ratio",
                                "expected": 0.25,
                                "actual": 0.61,
                                "passed": False,
                            }
                        ]
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    assert result["benchmark_quality_summary"] == {
        "expectation_count": 1,
        "passed_expectation_count": 0,
        "failed_expectation_count": 1,
        "pass_rate": 0.0,
        "metric_result_limit": 10,
        "metric_result_count": 1,
        "metric_result_total_count": 1,
        "metric_result_truncated": False,
        "metric_results": [
            {
                "metric": "max_template_noise_ratio",
                "expectation_count": 1,
                "passed_expectation_count": 0,
                "failed_expectation_count": 1,
                "pass_rate": 0.0,
                "expected_values": [0.25],
                "actual_values": [0.61],
                "actual_count": 1,
                "missing_actual_count": 0,
                "failed_url_count": 1,
                "failed_url_preview_limit": 5,
                "failed_url_preview_count": 1,
                "failed_url_preview_truncated": False,
                "failed_urls": ["https://example.com/article/1"],
                "failed_example_preview_limit": 5,
                "failed_example_preview_count": 1,
                "failed_example_preview_truncated": False,
                "failed_examples": [
                    {
                        "url": "https://example.com/article/1",
                        "expected": 0.25,
                        "actual": 0.61,
                    }
                ],
                "repair_hint": {
                    "profile": "guardrails-inspired-benchmark-quality-repair-v1",
                    "target": "readable_text_extraction.readability_signal.template_noise_ratio",
                    "instruction": (
                        "Filter navigation, sidebar, footer, and repeated template text before saving "
                        "readable content."
                    ),
                },
            }
        ],
        "metric_limit": 10,
        "metric_count": 1,
        "metric_total_count": 1,
        "metric_truncated": False,
        "metrics": ["max_template_noise_ratio"],
        "failed_count": 1,
        "failed_metric_limit": 10,
        "failed_metric_count": 1,
        "failed_metric_total_count": 1,
        "failed_metric_truncated": False,
        "failed_metrics": ["max_template_noise_ratio"],
    }


def test_serialize_generated_script_run_marks_benchmark_quality_failed_preview_truncated() -> None:
    row = SimpleNamespace(
        id=78,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": f"https://example.com/article/{index}",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": "max_template_noise_ratio",
                                "expected": 0.25,
                                "actual": 0.5 + index / 100,
                                "passed": False,
                            }
                        ]
                    },
                }
                for index in range(7)
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    metric = result["benchmark_quality_summary"]["metric_results"][0]
    assert metric["failed_url_count"] == 7
    assert metric["failed_url_preview_limit"] == 5
    assert metric["failed_url_preview_count"] == 5
    assert metric["failed_url_preview_truncated"] is True
    assert len(metric["failed_urls"]) == 5
    assert metric["failed_example_preview_limit"] == 5
    assert metric["failed_example_preview_count"] == 5
    assert metric["failed_example_preview_truncated"] is True
    assert len(metric["failed_examples"]) == 5


def test_serialize_generated_script_run_bounds_benchmark_quality_metrics() -> None:
    row = SimpleNamespace(
        id=79,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": f"quality_metric_{index:02d}",
                                "expected": 1,
                                "actual": 0,
                                "passed": False,
                            }
                            for index in range(12)
                        ]
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    summary = result["benchmark_quality_summary"]
    assert summary["metric_result_limit"] == 10
    assert summary["metric_result_count"] == 10
    assert summary["metric_result_total_count"] == 12
    assert summary["metric_result_truncated"] is True
    assert [item["metric"] for item in summary["metric_results"]] == [
        f"quality_metric_{index:02d}" for index in range(10)
    ]
    assert summary["metric_limit"] == 10
    assert summary["metric_count"] == 10
    assert summary["metric_total_count"] == 12
    assert summary["metric_truncated"] is True
    assert summary["metrics"] == [f"quality_metric_{index:02d}" for index in range(10)]
    assert summary["failed_count"] == 12
    assert summary["failed_metric_limit"] == 10
    assert summary["failed_metric_count"] == 10
    assert summary["failed_metric_total_count"] == 12
    assert summary["failed_metric_truncated"] is True
    assert summary["failed_metrics"] == [f"quality_metric_{index:02d}" for index in range(10)]


def test_serialize_generated_script_run_includes_saved_information_summary() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="saved_information_quality_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {
                        "fields": {
                            "title": "Launch Notes",
                            "author": "Ada",
                            "published_at": "2026-05-20",
                            "empty": "",
                        },
                        "field_provenance": {"author": ".byline", "raw_blob": {"selector": ".byline", "text": "Ada"}},
                        "field_confidences": {"author": 0.91},
                        "readable_text": "raw text must not be copied",
                        "readable_text_extraction": {
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.18,
                                "useful_text_signature": {"digest": "digest-a"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            }
                        },
                    },
                    "benchmark_expectation": {
                        "schema_field_expectations": [
                            {
                                "field": "author",
                                "passed": False,
                                "actual": "Ada",
                                "actual_provenance": {"selector": ".wrong", "text": "Ada"},
                                "provenance_passed": False,
                                "actual_confidence": 0.91,
                                "confidence_passed": True,
                            }
                        ],
                        "quality_expectations": [
                            {
                                "metric": "max_template_noise_ratio",
                                "expected": 0.25,
                                "actual": 0.61,
                                "passed": False,
                            }
                        ],
                    },
                },
                {
                    "url": "https://example.com/article/2",
                    "success": False,
                    "result": {
                        "structured_fields": {},
                        "readability_signal": {
                            "is_probably_readable": False,
                            "template_noise_ratio": 0.61,
                        },
                    },
                    "error_kind": "RuntimeError",
                },
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    saved_information_summary = dict(result["saved_information_summary"])
    record_identity_evidence = saved_information_summary.pop("record_identity_evidence")
    assert record_identity_evidence["profile"] == "airbyte-singer-inspired-saved-record-identity-v1"
    assert record_identity_evidence["source"] == "evaluation_json.trial_results.result.fields"
    assert record_identity_evidence["record_count"] == 1
    assert record_identity_evidence["identity_digest_count"] == 1
    assert "Ada" not in json.dumps(record_identity_evidence)
    assert saved_information_summary == {
        "profile": "generated-crawler-saved-information-summary-v1",
        "source": "evaluation_json.trial_results",
        "trial_count": 2,
        "successful_trial_count": 1,
        "result_with_structured_fields_count": 1,
        "saved_record_count": 0,
        "structured_field_count": 3,
        "non_empty_structured_field_count": 3,
        "field_limit": 10,
        "field_count": 3,
        "field_total_count": 3,
        "field_truncated": False,
        "fields": ["author", "published_at", "title"],
        "readability_signal_count": 2,
        "probably_readable_count": 1,
        "low_noise_readable_count": 1,
        "template_noise_ratio_max": 0.61,
        "useful_text_digest_count": 1,
        "unique_useful_text_digest_count": 1,
        "near_duplicate_fingerprint_count": 1,
        "quality_expectation_failed_count": 1,
        "failed_quality_metric_limit": 10,
        "failed_quality_metric_count": 1,
        "failed_quality_metric_total_count": 1,
        "failed_quality_metric_truncated": False,
        "failed_quality_metrics": ["max_template_noise_ratio"],
        "schema_field_expectation_failed_count": 1,
        "failed_schema_field_limit": 10,
        "failed_schema_field_count": 1,
        "failed_schema_field_total_count": 1,
        "failed_schema_field_truncated": False,
        "failed_schema_fields": ["author"],
        "provenance_failure_count": 1,
        "confidence_failure_count": 0,
        "limitations": [
            "summary_only",
            "not_raw_text_store",
            "not_template_deduplication_decision",
            "not_entity_resolution",
        ],
    }
    assert "raw text must not be copied" not in json.dumps(result["saved_information_summary"])
    assert "raw_blob" not in json.dumps(result["saved_information_summary"])


def test_serialize_generated_script_run_includes_saved_record_identity_evidence() -> None:
    row = SimpleNamespace(
        id=80,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/items",
                    "success": True,
                    "result": {
                        "record_type": "article",
                        "record_identity": {
                            "key_fields": ["url", "title"],
                            "incremental_cursor_field": "updated_at",
                        },
                        "saved_records": [
                            {
                                "url": "https://example.com/items/1",
                                "title": "Launch Notes",
                                "updated_at": "2026-05-20T10:00:00Z",
                                "body": "raw body must not be copied",
                            },
                            {
                                "url": "https://example.com/items/2",
                                "title": "Release Notes",
                                "updated_at": "2026-05-20T11:00:00Z",
                                "body": "second raw body must not be copied",
                            },
                        ],
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    summary = result["saved_information_summary"]
    assert summary["saved_record_count"] == 2
    assert summary["structured_field_count"] == 0
    assert summary["record_identity_evidence"] == {
        "profile": "airbyte-singer-inspired-saved-record-identity-v1",
        "source": "evaluation_json.trial_results.result.saved_records",
        "record_count": 2,
        "key_fields": ["url", "title"],
        "field_names": ["body", "title", "updated_at", "url"],
        "identity_digest_count": 2,
        "identity_digest_preview_limit": 5,
        "identity_digests": sorted(
            [
                hashlib.sha256(
                    json.dumps(
                        {
                            "key_fields": {
                                "title": "Launch Notes",
                                "url": "https://example.com/items/1",
                            },
                            "record_type": "article",
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                        default=str,
                    ).encode()
                ).hexdigest(),
                hashlib.sha256(
                    json.dumps(
                        {
                            "key_fields": {
                                "title": "Release Notes",
                                "url": "https://example.com/items/2",
                            },
                            "record_type": "article",
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                        default=str,
                    ).encode()
                ).hexdigest(),
            ]
        ),
        "identity_digests_truncated": False,
        "record_type": "article",
        "incremental_cursor_field": "updated_at",
        "cursor_value_digest_preview_limit": 5,
        "cursor_value_digest_count": 2,
        "cursor_value_digest_preview_count": 2,
        "cursor_value_digests": sorted(
            [
                hashlib.sha256(
                    json.dumps("2026-05-20T10:00:00Z", sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()
                ).hexdigest(),
                hashlib.sha256(
                    json.dumps("2026-05-20T11:00:00Z", sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()
                ).hexdigest(),
            ]
        ),
        "cursor_value_digests_truncated": False,
        "limitations": [
            "compact_identity_evidence_only",
            "raw_record_not_persisted",
            "not_entity_store",
            "not_deduplication_decision",
        ],
    }
    assert "Launch Notes" not in json.dumps(summary["record_identity_evidence"])
    assert "raw body must not be copied" not in json.dumps(summary["record_identity_evidence"])


def test_serialize_generated_script_run_adds_near_duplicate_storage_skip_advisory() -> None:
    row = SimpleNamespace(
        id=82,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="near_duplicate_saved_information",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {
                        "structured_fields": {"title": "Launch Notes"},
                        "readability_signal": {
                            "is_probably_readable": True,
                            "template_noise_ratio": 0.1,
                            "useful_text_signature": {"digest": "digest-a"},
                            "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                        },
                    },
                },
                {
                    "url": "https://example.com/article/2",
                    "success": True,
                    "result": {
                        "structured_fields": {"title": "Launch Notes Updated"},
                        "readability_signal": {
                            "is_probably_readable": True,
                            "template_noise_ratio": 0.11,
                            "useful_text_signature": {"digest": "digest-b"},
                            "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                        },
                    },
                },
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    advisory = result["saved_information_summary"]["near_duplicate_storage_skip_advisory"]
    assert advisory == {
        "profile": "simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1",
        "source": "evaluation_json.trial_results[*].result.readability_signal.near_duplicate_signature",
        "hamming_distance_threshold": 8,
        "observed_fingerprint_count": 2,
        "unique_fingerprint_count": 2,
        "near_duplicate_candidate_count": 1,
        "near_duplicate_cluster_count": 1,
        "candidate_pair_limit": 10,
        "candidate_pair_count": 1,
        "candidate_pair_truncated": False,
        "candidate_pairs": [
            {
                "candidate_index": 1,
                "reference_index": 0,
                "hamming_distance": 1,
            }
        ],
        "limitations": [
            "compact_advisory_only",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_exact_content_hash",
            "raw_text_not_returned",
            "raw_urls_not_returned",
        ],
    }
    assert "Launch Notes Updated" not in json.dumps(advisory)


def test_serialize_generated_script_run_includes_selector_relocation_summary_without_raw_values() -> None:
    row = SimpleNamespace(
        id=84,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="selector_drift",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {
                        "selector_relocation_evidence": [
                            {
                                "field": "title",
                                "original_selector_hash": "selector-hash-title",
                                "candidate_count": 4,
                                "best_similarity": 0.94,
                                "decision": "accepted",
                                "raw_text": "Launch Notes must not be copied",
                            },
                            {
                                "field": "body",
                                "original_selector_hash": "selector-hash-body",
                                "candidate_count": 2,
                                "best_similarity": 0.66,
                                "decision": "needs_review",
                                "raw_text": "Article body must not be copied",
                            },
                        ]
                    },
                },
                {
                    "url": "https://example.com/article/2",
                    "success": False,
                    "selector_relocation_evidence": [
                        {
                            "field": "author",
                            "original_selector_hash": "selector-hash-author",
                            "candidate_count": 0,
                            "best_similarity": 0.0,
                            "decision": "rejected",
                            "candidate_text": "Ada must not be copied",
                        }
                    ],
                },
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)
    summary_result = serialize_generated_script_run_summary(row)

    expected = {
        "profile": "scrapling-inspired-selector-relocation-summary-v1",
        "source": "evaluation_json.trial_results.selector_relocation_evidence",
        "trial_count": 2,
        "relocation_trial_count": 2,
        "relocation_evidence_count": 3,
        "field_limit": 10,
        "field_count": 3,
        "field_total_count": 3,
        "field_truncated": False,
        "fields": ["author", "body", "title"],
        "decision_counts": {"accepted": 1, "needs_review": 1, "rejected": 1},
        "similarity_buckets": {
            "high_gte_0_85": 1,
            "medium_gte_0_50": 1,
            "low_lt_0_50": 1,
            "missing": 0,
        },
        "candidate_count_total": 6,
        "accepted_count": 1,
        "needs_review_count": 1,
        "rejected_count": 1,
        "limitations": [
            "compact_summary_only",
            "not_selector_relocation_runtime",
            "not_auto_selector_promotion",
            "not_raw_dom_snapshot",
            "not_raw_urls",
            "not_raw_field_values",
        ],
    }
    assert result["selector_relocation_summary"] == expected
    assert summary_result["selector_relocation_summary"] == expected
    assert "Launch Notes must not be copied" not in json.dumps(result["selector_relocation_summary"])
    assert "https://example.com/article" not in json.dumps(result["selector_relocation_summary"])


def test_serialize_generated_script_run_counts_all_near_duplicate_candidates_when_pair_preview_truncates() -> None:
    row = SimpleNamespace(
        id=83,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="near_duplicate_saved_information",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": f"https://example.com/article/{index}",
                    "success": True,
                    "result": {
                        "structured_fields": {"title": f"Article {index}"},
                        "readability_signal": {
                            "is_probably_readable": True,
                            "template_noise_ratio": 0.1,
                            "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                        },
                    },
                }
                for index in range(13)
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    advisory = result["saved_information_summary"]["near_duplicate_storage_skip_advisory"]
    assert advisory["observed_fingerprint_count"] == 13
    assert advisory["near_duplicate_candidate_count"] == 12
    assert advisory["near_duplicate_cluster_count"] == 1
    assert advisory["candidate_pair_limit"] == 10
    assert advisory["candidate_pair_count"] == 10
    assert advisory["candidate_pair_truncated"] is True
    assert len(advisory["candidate_pairs"]) == 10
    assert "https://example.com" not in json.dumps(advisory)
    assert "Article 12" not in json.dumps(advisory)


def test_serialize_generated_script_run_includes_compact_browser_trace_summary_without_raw_snapshots() -> None:
    trace = [
        {
            "tool_name": "browser.navigate",
            "action": "navigate",
            "target": "https://example.com/articles",
            "status": "passed",
            "dom_snapshot": "<html><body>large template</body></html>",
        },
        {
            "tool_name": "browser.click",
            "action": "click",
            "target": "a.next",
            "status": "failed",
            "error_kind": "TimeoutError",
            "screenshot_base64": "raw-image-bytes",
        },
    ]
    compact_actions = [
        {
            "trial_index": 0,
            "step_index": 0,
            "tool_name": "browser.navigate",
            "action": "navigate",
            "status": "passed",
            "target_hash_prefix": hashlib.sha256(b"https://example.com/articles").hexdigest()[:16],
        },
        {
            "trial_index": 0,
            "step_index": 1,
            "tool_name": "browser.click",
            "action": "click",
            "status": "failed",
            "target_hash_prefix": hashlib.sha256(b"a.next").hexdigest()[:16],
            "error_kind": "TimeoutError",
        },
    ]
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="browser_trace_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/articles",
                    "success": False,
                    "result": {"browser_action_trace": trace},
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    assert result["browser_trace_summary"] == {
        "profile": "playwright-stagehand-inspired-browser-action-trace-summary-v1",
        "source": "evaluation_json.trial_results.browser_action_trace",
        "trial_count": 1,
        "traced_trial_count": 1,
        "action_count": 2,
        "failed_action_count": 1,
        "tool_names": ["browser.navigate", "browser.click"],
        "action_names": ["navigate", "click"],
        "trace_digest": hashlib.sha256(
            json.dumps(compact_actions, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        ).hexdigest(),
        "raw_trace_persisted": False,
        "raw_dom_snapshot_persisted": False,
        "failed_actions_preview_limit": 3,
        "failed_actions_preview_count": 1,
        "failed_actions_preview_truncated": False,
        "failed_actions_preview": [
            {
                "trial_index": 0,
                "trial_url_hash_prefix": hashlib.sha256(b"https://example.com/articles").hexdigest()[:16],
                "step_index": 1,
                "tool_name": "browser.click",
                "action": "click",
                "status": "failed",
                "error_kind": "TimeoutError",
            }
        ],
        "limitations": [
            "summary_only",
            "not_playwright_trace_zip",
            "not_dom_snapshot_store",
            "not_screenshot_store",
            "not_functional_correctness_decision",
        ],
    }
    encoded_summary = json.dumps(result["browser_trace_summary"])
    assert "large template" not in encoded_summary
    assert "raw-image-bytes" not in encoded_summary
    assert "https://example.com/articles" not in encoded_summary


def test_serialize_generated_script_run_marks_browser_trace_failed_actions_preview_truncated() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="browser_trace_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/articles",
                    "success": False,
                    "result": {
                        "browser_action_trace": [
                            {
                                "tool_name": "browser.click",
                                "action": "click",
                                "target": f"a.step-{step_index}",
                                "status": "failed",
                                "error_kind": "TimeoutError",
                            }
                            for step_index in range(4)
                        ]
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)
    summary = result["browser_trace_summary"]

    assert summary["failed_action_count"] == 4
    assert summary["failed_actions_preview_limit"] == 3
    assert summary["failed_actions_preview_count"] == 3
    assert summary["failed_actions_preview_truncated"] is True
    assert len(summary["failed_actions_preview"]) == 3


def test_serialize_generated_script_run_summary_includes_compact_browser_trace_summary() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="browser_trace_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/articles",
                    "success": False,
                    "browser_trace": {
                        "steps": [
                            {
                                "tool_name": "browser.wait",
                                "action": "wait",
                                "status": "passed",
                            }
                        ]
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    assert result["browser_trace_summary"]["profile"] == "playwright-stagehand-inspired-browser-action-trace-summary-v1"
    assert result["browser_trace_summary"]["action_count"] == 1
    assert result["browser_trace_summary"]["tool_names"] == ["browser.wait"]
    assert result["browser_trace_summary"]["raw_dom_snapshot_persisted"] is False


def test_serialize_generated_script_run_summary_includes_benchmark_quality_summary() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": "require_probably_readable",
                                "expected": True,
                                "actual": True,
                                "passed": True,
                            },
                            {
                                "metric": "min_readability_score",
                                "expected": 20,
                                "actual": 28,
                                "passed": True,
                            },
                        ]
                    },
                },
                {
                    "url": "https://example.com/article/2",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": "require_probably_readable",
                                "expected": True,
                                "actual": False,
                                "passed": False,
                            },
                            {
                                "metric": "min_readability_score",
                                "expected": 20,
                                "actual": 8,
                                "passed": False,
                            },
                        ]
                    },
                },
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    assert result["benchmark_quality_summary"] == {
        "expectation_count": 4,
        "passed_expectation_count": 2,
        "failed_expectation_count": 2,
        "pass_rate": 0.5,
        "metric_result_limit": 10,
        "metric_result_count": 2,
        "metric_result_total_count": 2,
        "metric_result_truncated": False,
        "metric_results": [
            {
                "metric": "min_readability_score",
                "expectation_count": 2,
                "passed_expectation_count": 1,
                "failed_expectation_count": 1,
                "pass_rate": 0.5,
                "expected_values": [20],
                "actual_values": [8, 28],
                "actual_count": 2,
                "missing_actual_count": 0,
                "failed_url_count": 1,
                "failed_url_preview_limit": 5,
                "failed_url_preview_count": 1,
                "failed_url_preview_truncated": False,
                "failed_urls": ["https://example.com/article/2"],
                "failed_example_preview_limit": 5,
                "failed_example_preview_count": 1,
                "failed_example_preview_truncated": False,
                "failed_examples": [
                    {
                        "url": "https://example.com/article/2",
                        "expected": 20,
                        "actual": 8,
                    }
                ],
                "repair_hint": {
                    "profile": "guardrails-inspired-benchmark-quality-repair-v1",
                    "target": "readable_text_extraction.readability_signal.score",
                    "instruction": (
                        "Capture main content text and reduce boilerplate so readability_signal.score "
                        "meets the expected minimum."
                    ),
                },
            },
            {
                "metric": "require_probably_readable",
                "expectation_count": 2,
                "passed_expectation_count": 1,
                "failed_expectation_count": 1,
                "pass_rate": 0.5,
                "expected_values": [True],
                "actual_values": [False, True],
                "actual_count": 2,
                "missing_actual_count": 0,
                "failed_url_count": 1,
                "failed_url_preview_limit": 5,
                "failed_url_preview_count": 1,
                "failed_url_preview_truncated": False,
                "failed_urls": ["https://example.com/article/2"],
                "failed_example_preview_limit": 5,
                "failed_example_preview_count": 1,
                "failed_example_preview_truncated": False,
                "failed_examples": [
                    {
                        "url": "https://example.com/article/2",
                        "expected": True,
                        "actual": False,
                    }
                ],
                "repair_hint": {
                    "profile": "guardrails-inspired-benchmark-quality-repair-v1",
                    "target": "readable_text_extraction.readability_signal.is_probably_readable",
                    "instruction": (
                        "Change selectors or save policy to capture reader-like main content instead of "
                        "navigation or template text."
                    ),
                },
            },
        ],
        "metric_limit": 10,
        "metric_count": 2,
        "metric_total_count": 2,
        "metric_truncated": False,
        "metrics": ["min_readability_score", "require_probably_readable"],
        "failed_count": 2,
        "failed_metric_limit": 10,
        "failed_metric_count": 2,
        "failed_metric_total_count": 2,
        "failed_metric_truncated": False,
        "failed_metrics": ["min_readability_score", "require_probably_readable"],
    }


def test_serialize_generated_script_run_summary_includes_saved_information_summary() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="saved_information_quality_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {
                        "structured_fields": {"title": "Launch Notes", "author": "Ada"},
                        "readability_signal": {
                            "is_probably_readable": True,
                            "template_noise_ratio": 0.12,
                            "useful_text_signature": {"digest": "digest-a"},
                            "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                        },
                    },
                    "benchmark_expectation": {
                        "schema_field_expectations": [
                            {"field": "title", "passed": True, "confidence_passed": True, "provenance_passed": True}
                        ],
                        "quality_expectations": [
                            {"metric": "require_probably_readable", "expected": True, "actual": True, "passed": True}
                        ],
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    saved_information_summary = dict(result["saved_information_summary"])
    record_identity_evidence = saved_information_summary.pop("record_identity_evidence")
    assert record_identity_evidence["profile"] == "airbyte-singer-inspired-saved-record-identity-v1"
    assert record_identity_evidence["source"] == "evaluation_json.trial_results.result.structured_fields"
    assert record_identity_evidence["record_count"] == 1
    assert record_identity_evidence["identity_digest_count"] == 1
    assert "Launch Notes" not in json.dumps(record_identity_evidence)
    assert saved_information_summary == {
        "profile": "generated-crawler-saved-information-summary-v1",
        "source": "evaluation_json.trial_results",
        "trial_count": 1,
        "successful_trial_count": 1,
        "result_with_structured_fields_count": 1,
        "saved_record_count": 0,
        "structured_field_count": 2,
        "non_empty_structured_field_count": 2,
        "field_limit": 10,
        "field_count": 2,
        "field_total_count": 2,
        "field_truncated": False,
        "fields": ["author", "title"],
        "readability_signal_count": 1,
        "probably_readable_count": 1,
        "low_noise_readable_count": 1,
        "template_noise_ratio_max": 0.12,
        "useful_text_digest_count": 1,
        "unique_useful_text_digest_count": 1,
        "near_duplicate_fingerprint_count": 1,
        "quality_expectation_failed_count": 0,
        "failed_quality_metric_limit": 10,
        "failed_quality_metric_count": 0,
        "failed_quality_metric_total_count": 0,
        "failed_quality_metric_truncated": False,
        "failed_quality_metrics": [],
        "schema_field_expectation_failed_count": 0,
        "failed_schema_field_limit": 10,
        "failed_schema_field_count": 0,
        "failed_schema_field_total_count": 0,
        "failed_schema_field_truncated": False,
        "failed_schema_fields": [],
        "provenance_failure_count": 0,
        "confidence_failure_count": 0,
        "limitations": [
            "summary_only",
            "not_raw_text_store",
            "not_template_deduplication_decision",
            "not_entity_resolution",
        ],
    }


def test_serialize_generated_script_run_summary_bounds_saved_information_fields() -> None:
    row = SimpleNamespace(
        id=78,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {
                        "structured_fields": {
                            f"field_{index:02d}": f"value-{index}"
                            for index in range(12)
                        },
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)
    summary = result["saved_information_summary"]

    assert summary["field_limit"] == 10
    assert summary["field_count"] == 10
    assert summary["field_total_count"] == 12
    assert summary["field_truncated"] is True
    assert summary["fields"] == [f"field_{index:02d}" for index in range(10)]


def test_serialize_generated_script_run_summary_bounds_saved_information_failed_quality_metrics() -> None:
    row = SimpleNamespace(
        id=79,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="saved_information_quality_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": f"metric_{index:02d}",
                                "expected": True,
                                "actual": False,
                                "passed": False,
                            }
                            for index in range(12)
                        ],
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)
    summary = result["saved_information_summary"]

    assert summary["failed_quality_metric_limit"] == 10
    assert summary["failed_quality_metric_count"] == 10
    assert summary["failed_quality_metric_total_count"] == 12
    assert summary["failed_quality_metric_truncated"] is True
    assert summary["failed_quality_metrics"] == [f"metric_{index:02d}" for index in range(10)]


def test_serialize_generated_script_run_summary_bounds_saved_information_failed_schema_fields() -> None:
    row = SimpleNamespace(
        id=79,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="saved_information_quality_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "schema_field_expectations": [
                            {
                                "field": f"field_{index:02d}",
                                "expected": True,
                                "actual": False,
                                "passed": False,
                            }
                            for index in range(12)
                        ],
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)
    summary = result["saved_information_summary"]

    assert summary["failed_schema_field_limit"] == 10
    assert summary["failed_schema_field_count"] == 10
    assert summary["failed_schema_field_total_count"] == 12
    assert summary["failed_schema_field_truncated"] is True
    assert summary["failed_schema_fields"] == [f"field_{index:02d}" for index in range(10)]


def test_serialize_generated_script_run_summary_includes_validation_outcome_summary() -> None:
    row = SimpleNamespace(
        id=81,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "schema_field_expectations": [
                            {
                                "field": "title",
                                "passed": True,
                                "confidence_passed": True,
                                "provenance_passed": True,
                            }
                        ],
                        "quality_expectations": [
                            {"metric": "require_probably_readable", "expected": True, "actual": True, "passed": True}
                        ],
                    },
                },
                {
                    "url": "https://example.com/article/2",
                    "success": True,
                    "benchmark_expectation": {
                        "schema_field_expectations": [
                            {
                                "field": "author",
                                "passed": False,
                                "actual": "Ada",
                                "actual_provenance": {"raw": "must-not-copy"},
                                "confidence_passed": False,
                                "provenance_passed": False,
                            }
                        ],
                        "quality_expectations": [
                            {"metric": "max_template_noise_ratio", "expected": 0.25, "actual": 0.61, "passed": False}
                        ],
                    },
                },
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    assert result["validation_outcome_summary"] == {
        "profile": "great-expectations-guardrails-inspired-generated-validation-outcomes-v1",
        "source": "evaluation_json.trial_results.benchmark_expectation",
        "acceptance_status": "needs_review",
        "acceptance_reason": "benchmark_expectations_failed",
        "quality_gate_status": "needs_repair",
        "trial_count": 2,
        "validated_trial_count": 2,
        "expectation_count": 4,
        "passed_expectation_count": 2,
        "failed_expectation_count": 2,
        "pass_rate": 0.5,
        "quality_expectation_count": 2,
        "schema_field_expectation_count": 2,
        "failed_quality_metric_limit": 10,
        "failed_quality_metric_count": 1,
        "failed_quality_metric_total_count": 1,
        "failed_quality_metric_truncated": False,
        "failed_quality_metrics": ["max_template_noise_ratio"],
        "failed_schema_field_limit": 10,
        "failed_schema_field_count": 1,
        "failed_schema_field_total_count": 1,
        "failed_schema_field_truncated": False,
        "failed_schema_fields": ["author"],
        "confidence_failure_count": 1,
        "provenance_failure_count": 1,
        "repair_target_limit": 10,
        "repair_target_count": 1,
        "repair_target_total_count": 1,
        "repair_target_truncated": False,
        "repair_targets": ["readable_text_extraction.readability_signal.template_noise_ratio"],
        "limitations": [
            "summary_only",
            "not_raw_validation_store",
            "not_prompt_retry",
            "not_auto_activation_decision",
        ],
    }
    assert "must-not-copy" not in json.dumps(result["validation_outcome_summary"])


def test_serialize_generated_script_run_summary_bounds_validation_outcome_failed_quality_metrics() -> None:
    row = SimpleNamespace(
        id=82,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": f"metric_{index:02d}",
                                "expected": True,
                                "actual": False,
                                "passed": False,
                            }
                            for index in range(12)
                        ],
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)
    summary = result["validation_outcome_summary"]

    assert summary["failed_quality_metric_limit"] == 10
    assert summary["failed_quality_metric_count"] == 10
    assert summary["failed_quality_metric_total_count"] == 12
    assert summary["failed_quality_metric_truncated"] is True
    assert summary["failed_quality_metrics"] == [f"metric_{index:02d}" for index in range(10)]


def test_serialize_generated_script_run_summary_bounds_validation_outcome_failed_schema_fields() -> None:
    row = SimpleNamespace(
        id=83,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "schema_field_expectations": [
                            {
                                "field": f"field_{index:02d}",
                                "expected": "non-empty",
                                "actual": "",
                                "passed": False,
                            }
                            for index in range(12)
                        ],
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)
    summary = result["validation_outcome_summary"]

    assert summary["failed_schema_field_limit"] == 10
    assert summary["failed_schema_field_count"] == 10
    assert summary["failed_schema_field_total_count"] == 12
    assert summary["failed_schema_field_truncated"] is True
    assert summary["failed_schema_fields"] == [f"field_{index:02d}" for index in range(10)]


def test_serialize_generated_script_run_summary_bounds_validation_outcome_repair_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    def repair_hint(metric: str) -> dict[str, str]:
        return {"target": f"target.{metric}", "instruction": "repair generated validation target"}

    monkeypatch.setattr(generated_runs_module, "_benchmark_quality_repair_hint_for_metric", repair_hint)
    row = SimpleNamespace(
        id=84,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": f"metric_{index:02d}",
                                "expected": True,
                                "actual": False,
                                "passed": False,
                            }
                            for index in range(12)
                        ],
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)
    summary = result["validation_outcome_summary"]

    assert summary["repair_target_limit"] == 10
    assert summary["repair_target_count"] == 10
    assert summary["repair_target_total_count"] == 12
    assert summary["repair_target_truncated"] is True
    assert summary["repair_targets"] == [f"target.metric_{index:02d}" for index in range(10)]


def test_generated_script_run_summary_includes_compact_repair_attempt_summary_without_raw_payloads() -> None:
    summary = serialize_generated_script_run_summary(
        SimpleNamespace(
            id=311,
            script_id=13,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated_spec",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            generation_json={
                "script_name": "generated_spec_repaired",
                "script_path": "/tmp/generated_spec_repaired.py",
                "generated_spec_repair_summary": {
                    "profile": "guardrails-instructor-inspired-generated-spec-repair-summary-v1",
                    "source": "generated_spec_validation",
                    "repair_attempt_count": 1,
                    "repair_attempts_used": 1,
                    "status_counts": {"invalid": 1},
                    "errors": [{"message": "must-not-copy"}],
                },
            },
            evaluation_json={
                "evaluation_repair_summary": {
                    "profile": "guardrails-instructor-inspired-evaluation-repair-summary-v1",
                    "source": "evaluation_feedback",
                    "repair_attempt_count": 2,
                    "repair_cycle_count": 2,
                    "acceptance_status_counts": {"needs_review": 1, "accepted": 1},
                    "previous_feedback": {
                        "summary": "must-not-copy",
                        "url": "https://example.com/private/article",
                    },
                }
            },
            profile_json={},
            lineage_json={},
            created_at=None,
        )
    )

    assert summary["repair_attempt_summary"] == {
        "profile": "guardrails-instructor-inspired-generated-repair-attempt-summary-v1",
        "source": "generation_json.generated_spec_repair_summary_and_evaluation_json.evaluation_repair_summary",
        "generation_repair_attempt_count": 1,
        "evaluation_repair_attempt_count": 2,
        "evaluation_repair_cycle_count": 2,
        "total_repair_attempt_count": 3,
        "repair_attempt_sources": ["evaluation_feedback", "generated_spec_validation"],
        "repair_attempt_source_counts": {
            "evaluation_feedback": 2,
            "generated_spec_validation": 1,
        },
        "limitations": [
            "compact_summary_only",
            "not_raw_validation_errors",
            "not_raw_evaluation_feedback",
            "not_raw_urls",
            "not_raw_field_values",
            "not_raw_prompt_or_completion",
        ],
    }
    dumped = json.dumps(summary["repair_attempt_summary"])
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped


def test_generated_script_run_summary_includes_browser_escalation_summary_without_raw_payloads() -> None:
    summary = serialize_generated_script_run_summary(
        SimpleNamespace(
            id=411,
            script_id=17,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="schema_validation_failures",
            samples_json=[],
            generation_json={"script_name": "generated", "script_path": "/tmp/generated.py"},
            evaluation_json={
                "browser_escalation_summary": {
                    "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
                    "source": "generated_workflow.browser_escalation_recommendation",
                    "current_runtime_mode": "requests_only",
                    "recommended_runtime_mode": "selective_render",
                    "trigger": "schema_validation_failures",
                    "reason_count": 1,
                    "reasons": [
                        "rendered content is required for extraction",
                        "https://example.com/private",
                    ],
                    "raw_validation_payload": "must-not-copy",
                    "raw_url": "https://example.com/private",
                    "limitations": [
                        "compact_summary_only",
                        "advisory_only",
                        "not_automatic_trial_rerun",
                        "not_runtime_browser_capability_grant",
                        "not_raw_validation_store",
                    ],
                }
            },
            profile_json={},
            lineage_json={},
            created_at=None,
        )
    )

    assert summary["browser_escalation_summary"] == {
        "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
        "source": "evaluation_json.browser_escalation_summary",
        "current_runtime_mode": "requests_only",
        "recommended_runtime_mode": "selective_render",
        "trigger": "schema_validation_failures",
        "reason_count": 1,
        "reasons": ["rendered content is required for extraction"],
        "limitations": [
            "compact_summary_only",
            "advisory_only",
            "not_automatic_trial_rerun",
            "not_runtime_browser_capability_grant",
            "not_raw_validation_store",
        ],
    }
    dumped = json.dumps(summary["browser_escalation_summary"])
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped


def test_generated_script_run_detail_sanitizes_nested_browser_escalation_summary() -> None:
    result = serialize_generated_script_run(
        SimpleNamespace(
            id=412,
            script_id=17,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            base_url=None,
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="schema_validation_failures",
            samples_json=[],
            generation_json={"script_name": "generated", "script_path": "/tmp/generated.py"},
            evaluation_json={
                "acceptance": {"status": "needs_review", "reason": "schema_validation_failures"},
                "browser_escalation_summary": {
                    "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
                    "source": "generated_workflow.browser_escalation_recommendation",
                    "current_runtime_mode": "requests_only",
                    "recommended_runtime_mode": "selective_render",
                    "trigger": "schema_validation_failures",
                    "reason_count": 1,
                    "reasons": [
                        "rendered content is required for extraction",
                        "https://example.com/private",
                    ],
                    "raw_validation_payload": "must-not-copy",
                    "raw_url": "https://example.com/private",
                },
            },
            registration_json={"script_id": 17, "status": "trial"},
            profile_json={},
            lineage_json={},
            created_at=None,
        )
    )

    assert result["browser_escalation_summary"] == {
        "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
        "source": "evaluation_json.browser_escalation_summary",
        "current_runtime_mode": "requests_only",
        "recommended_runtime_mode": "selective_render",
        "trigger": "schema_validation_failures",
        "reason_count": 1,
        "reasons": ["rendered content is required for extraction"],
        "limitations": [
            "compact_summary_only",
            "advisory_only",
            "not_automatic_trial_rerun",
            "not_runtime_browser_capability_grant",
            "not_raw_validation_store",
        ],
    }
    assert result["evaluation"]["browser_escalation_summary"] == result["browser_escalation_summary"]
    evaluation_text = json.dumps(result["evaluation"])
    assert "must-not-copy" not in evaluation_text
    assert "https://example.com" not in evaluation_text


class _GeneratedRunRowsQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)

    def order_by(self, *_args):
        return self

    def limit(self, limit: int):
        self._rows = self._rows[:limit]
        return self

    def all(self):
        return self._rows


class _GeneratedRunRowsDb:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedScriptRun:
            return _GeneratedRunRowsQuery(self.rows)
        raise AssertionError(f"removed generated AI ledger query should not run: {model}")

    def add(self, row) -> None:
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _PromptModelRolloutDecisionDb:
    def __init__(self, rows: list[object] | None = None) -> None:
        self.rows = list(rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1400 + len(self.added)
        row.created_at = getattr(row, "created_at", None)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _LearningSampleLabelQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)
        self._label_key: str | None = None
        self._split: str | None = None
        self._label_kind: str | None = None
        self._label_status: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "label_key":
            self._label_key = value
        if field_name == "split":
            self._split = value
        if field_name == "label_kind":
            self._label_kind = value
        if field_name == "label_status":
            self._label_status = value
        return self

    def first(self):
        for row in self._filtered_rows():
            if getattr(row, "label_key", None) == self._label_key:
                return row
        return None

    def order_by(self, *_args):
        return self

    def limit(self, limit: int):
        self._rows = self._filtered_rows()[:limit]
        return self

    def all(self):
        return self._filtered_rows()

    def _filtered_rows(self):
        rows = self._rows
        if self._split is not None:
            rows = [row for row in rows if getattr(row, "split", None) == self._split]
        if self._label_kind is not None:
            rows = [row for row in rows if getattr(row, "label_kind", None) == self._label_kind]
        if self._label_status is not None:
            rows = [row for row in rows if getattr(row, "label_status", None) == self._label_status]
        return rows


class _LearningSampleLabelDb:
    def __init__(self, rows: list[object] | None = None) -> None:
        self.rows = list(rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1450 + len(self.added)
        row.created_at = getattr(row, "created_at", None) or datetime(2026, 5, 25, tzinfo=timezone.utc)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _LearningSnapshotManifestQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows
        self._manifest_run_key: str | None = None
        self._manifest_status: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "manifest_run_key":
            self._manifest_run_key = value
        elif field_name == "manifest_status":
            self._manifest_status = value
        return self

    def first(self):
        for row in self._filtered_rows():
            if getattr(row, "manifest_run_key", None) == self._manifest_run_key:
                return row
        return None

    def order_by(self, *_args):
        return self

    def limit(self, limit: int):
        self._rows = self._filtered_rows()[:limit]
        return self

    def all(self):
        return self._filtered_rows()

    def _filtered_rows(self):
        rows = self._rows
        if self._manifest_status is not None:
            rows = [row for row in rows if getattr(row, "manifest_status", None) == self._manifest_status]
        return rows


class _LearningSnapshotExportWorkItemQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows
        self._id: int | None = None
        self._work_item_key: str | None = None
        self._export_status: str | None = None
        self._snapshot_id: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "id":
            self._id = value
        elif field_name == "work_item_key":
            self._work_item_key = value
        elif field_name == "export_status":
            self._export_status = value
        elif field_name == "snapshot_id":
            self._snapshot_id = value
        return self

    def first(self):
        rows = self._filtered_rows()
        if self._work_item_key is not None:
            for row in rows:
                if getattr(row, "work_item_key", None) == self._work_item_key:
                    return row
            return None
        return rows[0] if rows else None

    def order_by(self, *_args):
        return self

    def with_for_update(self):
        return self

    def limit(self, limit: int):
        self._rows = self._filtered_rows()[:limit]
        return self

    def all(self):
        return self._filtered_rows()

    def _filtered_rows(self):
        rows = self._rows
        if self._id is not None:
            rows = [row for row in rows if getattr(row, "id", None) == self._id]
        if self._export_status is not None:
            rows = [row for row in rows if getattr(row, "export_status", None) == self._export_status]
        if self._snapshot_id is not None:
            rows = [row for row in rows if getattr(row, "snapshot_id", None) == self._snapshot_id]
        return rows


class _LearningSnapshotExportResultQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows
        self._result_key: str | None = None
        self._result_status: str | None = None
        self._snapshot_id: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "result_key":
            self._result_key = value
        elif field_name == "result_status":
            self._result_status = value
        elif field_name == "snapshot_id":
            self._snapshot_id = value
        return self

    def first(self):
        rows = self._filtered_rows()
        if self._result_key is not None:
            for row in rows:
                if getattr(row, "result_key", None) == self._result_key:
                    return row
            return None
        return rows[0] if rows else None

    def order_by(self, *_args):
        return self

    def limit(self, limit: int):
        self._rows = self._filtered_rows()[:limit]
        return self

    def all(self):
        return self._filtered_rows()

    def _filtered_rows(self):
        rows = self._rows
        if self._result_status is not None:
            rows = [row for row in rows if getattr(row, "result_status", None) == self._result_status]
        if self._snapshot_id is not None:
            rows = [row for row in rows if getattr(row, "snapshot_id", None) == self._snapshot_id]
        return rows


class _LearningSnapshotManifestDb:
    def __init__(self, rows: list[object] | None = None) -> None:
        self.rows = list(rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1550 + len(self.added)
        row.created_at = getattr(row, "created_at", None) or datetime(2026, 5, 25, tzinfo=timezone.utc)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _PromptModelOfflineReplayWorkItemQuery:
    def __init__(self, rows: list[object], run_rows: list[object] | None = None) -> None:
        self._rows = list(rows)
        self._run_rows = list(run_rows or [])
        self._work_item_key: str | None = None
        self._result_key: str | None = None
        self._decision_key: str | None = None
        self._id: int | None = None
        self._prompt_key: str | None = None
        self._model: str | None = None
        self._replay_status: str | None = None
        self._result_status: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "id":
            self._id = value
        if field_name == "work_item_key":
            self._work_item_key = value
        if field_name == "result_key":
            self._result_key = value
        if field_name == "decision_key":
            self._decision_key = value
        if field_name == "prompt_key":
            self._prompt_key = value
        if field_name == "model":
            self._model = value
        if field_name == "replay_status":
            self._replay_status = value
        if field_name == "result_status":
            self._result_status = value
        return self

    def first(self):
        for row in self._filtered_rows():
            if getattr(row, "work_item_key", None) == self._work_item_key:
                return row
            if getattr(row, "result_key", None) == self._result_key:
                return row
            if getattr(row, "decision_key", None) == self._decision_key:
                return row
        return None

    def order_by(self, *_args):
        return self

    def with_for_update(self):
        return self

    def limit(self, limit: int):
        if self._run_rows:
            self._run_rows = self._run_rows[:limit]
        else:
            self._rows = self._filtered_rows()[:limit]
        return self

    def all(self):
        if self._run_rows:
            return self._run_rows
        return self._filtered_rows()

    def _filtered_rows(self):
        rows = self._rows
        if self._id is not None:
            rows = [row for row in rows if getattr(row, "id", None) == self._id]
        if self._prompt_key is not None:
            rows = [row for row in rows if getattr(row, "prompt_key", None) == self._prompt_key]
        if self._model is not None:
            rows = [row for row in rows if getattr(row, "model", None) == self._model]
        if self._replay_status is not None:
            rows = [row for row in rows if getattr(row, "replay_status", None) == self._replay_status]
        if self._result_status is not None:
            rows = [row for row in rows if getattr(row, "result_status", None) == self._result_status]
        return rows


class _PromptModelOfflineReplayWorkItemDb:
    def __init__(
        self,
        *,
        run_rows: list[object] | None = None,
        work_rows: list[object] | None = None,
        result_rows: list[object] | None = None,
        decision_rows: list[object] | None = None,
    ) -> None:
        self.run_rows = list(run_rows or [])
        self.work_rows = list(work_rows or [])
        self.result_rows = list(result_rows or [])
        self.decision_rows = list(decision_rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedScriptRun:
            return _PromptModelOfflineReplayWorkItemQuery([], run_rows=self.run_rows)
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1500 + len(self.added)
        row.created_at = getattr(row, "created_at", None) or datetime(2026, 5, 25, tzinfo=timezone.utc)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


def test_enforce_ai_call_token_quota_fails_closed_without_removed_ledger() -> None:
    now = datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc)
    service = GeneratedScriptRunService()

    result = service.enforce_ai_call_token_quota(
        _GeneratedRunRowsDb([]),
        max_tokens=1_000,
        window_seconds=3_600,
        requested_tokens=400,
        now=now,
    )

    assert result["profile"] == "openai-responses-generated-ai-call-token-quota-enforcement-v1"
    assert result["decision"] == "blocked"
    assert result["used_tokens"] == 0
    assert result["requested_tokens"] == 400
    assert result["projected_tokens"] == 400
    assert result["over_budget_tokens"] == 0
    assert result["removed_table"] == "generated_ai_call_quota_ledgers"
    assert result["removed_ledger_table_query"] is False
    assert "removed_quota_ledger_unavailable" in result["block_reasons"]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://example.com" not in dumped
    assert "must-not-copy" not in dumped


def test_record_generated_crawler_automation_requests_dedupes_by_run_key_without_launching_runs() -> None:
    scripts = [
        SimpleNamespace(id=21, status=ScriptStatus.ACTIVE, is_active=True, script_path="scripts/generated/active.py"),
        SimpleNamespace(id=22, status=ScriptStatus.TRIAL, is_active=True, script_path="scripts/generated/review.py"),
        SimpleNamespace(id=23, status=ScriptStatus.TRIAL, is_active=True, script_path="scripts/generated/repair.py"),
    ]
    good_trial = {
        "success": True,
        "result": {
            "saved_records": [{"title": "Must not leak", "url": "https://private.example/article/1"}],
            "record_identity": {"key_fields": ["url"], "record_type": "article"},
            "readability_signal": {
                "is_probably_readable": True,
                "template_noise_ratio": 0.1,
                "useful_text_signature": {"digest": "digest-good"},
            },
        },
        "benchmark_expectation": {
            "quality_expectations": [
                {"metric": "max_template_noise_ratio", "expected": 0.25, "actual": 0.1, "passed": True}
            ],
            "schema_field_expectations": [{"field": "title", "passed": True}],
        },
    }
    bad_trial = {
        "success": True,
        "result": {
            "fields": {"title": "Template"},
            "readability_signal": {"is_probably_readable": False, "template_noise_ratio": 0.9},
        },
        "benchmark_expectation": {
            "quality_expectations": [
                {"metric": "max_template_noise_ratio", "expected": 0.25, "actual": 0.9, "passed": False}
            ],
            "schema_field_expectations": [{"field": "title", "passed": False, "actual": "must-not-copy"}],
        },
    }
    runs = [
        SimpleNamespace(
            id=501,
            script_id=21,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="benchmark_expectations_passed",
            samples_json=[],
            profile_json={},
            generation_json={"stage": "generate"},
            evaluation_json={"stage": "evaluate", "trial_results": [good_trial]},
            created_at=None,
        ),
        SimpleNamespace(
            id=502,
            script_id=22,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="benchmark_expectations_passed",
            samples_json=[],
            profile_json={},
            generation_json={"stage": "generate"},
            evaluation_json={"stage": "evaluate", "trial_results": [good_trial]},
            created_at=None,
        ),
        SimpleNamespace(
            id=503,
            script_id=23,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="benchmark_expectations_failed",
            samples_json=[],
            profile_json={},
            generation_json={"stage": "generate"},
            evaluation_json={"stage": "evaluate", "trial_results": [bad_trial]},
            created_at=None,
        ),
    ]
    existing = SimpleNamespace(
        id=701,
        run_key="generated-crawler:schedule:script-21:run-501:status-active",
        script_id=21,
        latest_run_id=501,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="pending",
        request_json={"run_key_policy": {"advisory_only": True}},
    )
    db = _GeneratedAutomationRequestDb(
        {
            CrawlerScript: scripts,
            GeneratedScriptRun: runs,
            GeneratedCrawlerAutomationRequest: [existing],
        }
    )
    service = GeneratedScriptRunService()

    result = service.record_generated_crawler_automation_requests(db, limit=10)

    assert db.committed is True
    assert db.queries == [
        CrawlerScript,
        GeneratedScriptRun,
        GeneratedCrawlerAutomationRequest,
        GeneratedCrawlerAutomationRequest,
        GeneratedCrawlerAutomationRequest,
    ]
    assert len(db.added) == 2
    assert [row.run_key for row in db.added] == [
        "generated-crawler:sensor:script-22:run-502:status-ready_for_review",
        "generated-crawler:repair:script-23:run-503:status-needs_repair",
    ]
    assert db.added[0].request_status == "pending"
    assert db.added[0].request_json["execution_policy"]["launch_crawler"] is False
    assert db.added[0].request_json["run_key_policy"]["dedupe_scope"] == (
        "automation_kind_script_id_latest_run_id_deployment_status"
    )
    assert db.added[1].request_json["candidate"]["blockers"] == ["validation_failures_present"]
    assert result == {
        "profile": "temporal-inspired-generated-crawler-automation-request-ledger-v1",
        "source": "generated_crawler_automation_plan",
        "request_limit": 10,
        "input_candidate_count": 3,
        "input_candidate_total_count": 3,
        "input_candidate_truncated": False,
        "request_count": 3,
        "inserted_request_count": 2,
        "already_recorded_request_count": 1,
        "request_status_counts": {"already_recorded": 1, "inserted": 2},
        "requests": [
            {
                "request_id": 701,
                "run_key": "generated-crawler:schedule:script-21:run-501:status-active",
                "script_id": 21,
                "latest_run_id": 501,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "already_recorded",
            },
            {
                "request_id": 800,
                "run_key": "generated-crawler:sensor:script-22:run-502:status-ready_for_review",
                "script_id": 22,
                "latest_run_id": 502,
                "automation_kind": "sensor",
                "automation_status": "sensor_candidate",
                "deployment_status": "ready_for_review",
                "trigger": "deployment_ready_for_manual_review",
                "request_status": "inserted",
            },
            {
                "request_id": 801,
                "run_key": "generated-crawler:repair:script-23:run-503:status-needs_repair",
                "script_id": 23,
                "latest_run_id": 503,
                "automation_kind": "repair",
                "automation_status": "repair_candidate",
                "deployment_status": "needs_repair",
                "trigger": "validation_blockers_present",
                "request_status": "inserted",
            },
        ],
        "limitations": [
            "request_ledger_only",
            "derived_from_automation_plan",
            "not_workflow_runtime",
            "not_schedule_daemon",
            "not_crawler_execution",
            "not_persistent_cursor_store",
            "not_atomic_database_upsert",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "Must not leak" not in dumped
    assert "Template" not in dumped
    assert "must-not-copy" not in dumped
    assert "scripts/generated" not in dumped


def test_list_generated_crawler_automation_requests_filters_pending_with_bounded_preview() -> None:
    rows = [
        SimpleNamespace(
            id=701,
            run_key="generated-crawler:schedule:script-21:run-501:status-active",
            script_id=21,
            latest_run_id=501,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
            request_json={
                "candidate": {"url": "https://private.example/article/1"},
                "raw_script_source": "must-not-leak",
            },
        ),
        SimpleNamespace(
            id=702,
            run_key="generated-crawler:sensor:script-22:run-502:status-ready_for_review",
            script_id=22,
            latest_run_id=502,
            automation_kind="sensor",
            automation_status="sensor_candidate",
            deployment_status="ready_for_review",
            trigger="deployment_ready_for_manual_review",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 1, tzinfo=timezone.utc),
            request_json={},
        ),
        SimpleNamespace(
            id=703,
            run_key="generated-crawler:repair:script-23:run-503:status-needs_repair",
            script_id=23,
            latest_run_id=503,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 2, tzinfo=timezone.utc),
            request_json={},
        ),
        SimpleNamespace(
            id=704,
            run_key="generated-crawler:repair:script-24:run-504:status-needs_repair",
            script_id=24,
            latest_run_id=504,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="claimed",
            requested_at=datetime(2026, 5, 21, 10, 3, tzinfo=timezone.utc),
            request_json={},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.list_generated_crawler_automation_requests(db, limit=2, status="pending")

    assert db.committed is False
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert result == {
        "profile": "temporal-inspired-generated-crawler-automation-request-list-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 2,
        "request_status_filter": "pending",
        "request_count": 2,
        "request_truncated": True,
        "request_status_counts": {"pending": 2},
        "automation_kind_counts": {"schedule": 1, "sensor": 1},
        "requests": [
            {
                "request_id": 701,
                "run_key": "generated-crawler:schedule:script-21:run-501:status-active",
                "script_id": 21,
                "latest_run_id": 501,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "pending",
                "requested_at": "2026-05-21T10:00:00+00:00",
            },
            {
                "request_id": 702,
                "run_key": "generated-crawler:sensor:script-22:run-502:status-ready_for_review",
                "script_id": 22,
                "latest_run_id": 502,
                "automation_kind": "sensor",
                "automation_status": "sensor_candidate",
                "deployment_status": "ready_for_review",
                "trigger": "deployment_ready_for_manual_review",
                "request_status": "pending",
                "requested_at": "2026-05-21T10:01:00+00:00",
            },
        ],
        "limitations": [
            "read_only_ledger_view",
            "bounded_preview",
            "not_workflow_runtime",
            "not_schedule_daemon",
            "not_crawler_execution",
            "not_request_claim",
            "not_worker_lease",
            "not_persistent_cursor_store",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "must-not-leak" not in dumped


def test_list_generated_crawler_automation_requests_filters_by_automation_kind() -> None:
    rows = [
        SimpleNamespace(
            id=711,
            run_key="generated-crawler:schedule:script-31:run-511:status-active",
            script_id=31,
            latest_run_id=511,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 10, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/schedule"}},
        ),
        SimpleNamespace(
            id=712,
            run_key="generated-crawler:repair:script-32:run-512:status-needs_repair",
            script_id=32,
            latest_run_id=512,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 11, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/repair"}},
        ),
        SimpleNamespace(
            id=713,
            run_key="generated-crawler:repair:script-33:run-513:status-needs_repair",
            script_id=33,
            latest_run_id=513,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="claimed",
            requested_at=datetime(2026, 5, 21, 10, 12, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/claimed"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.list_generated_crawler_automation_requests(
        db,
        limit=20,
        status="pending",
        automation_kind="repair",
    )

    assert db.committed is False
    assert result["request_status_filter"] == "pending"
    assert result["automation_kind_filter"] == "repair"
    assert result["request_count"] == 1
    assert result["request_status_counts"] == {"pending": 1}
    assert result["automation_kind_counts"] == {"repair": 1}
    assert result["requests"] == [
        {
            "request_id": 712,
            "run_key": "generated-crawler:repair:script-32:run-512:status-needs_repair",
            "script_id": 32,
            "latest_run_id": 512,
            "automation_kind": "repair",
            "automation_status": "repair_candidate",
            "deployment_status": "needs_repair",
            "trigger": "validation_blockers_present",
            "request_status": "pending",
            "requested_at": "2026-05-21T10:11:00+00:00",
        }
    ]
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped


def test_requeue_failed_generated_crawler_automation_request_resets_terminal_state_without_execution() -> None:
    now = datetime(2026, 5, 21, 13, 0, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=735,
        run_key="generated-crawler:schedule:script-55:run-705:status-active",
        script_id=55,
        latest_run_id=705,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 5, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/requeue"}, "script_source": "must-not-leak"},
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="d" * 64,
        claim_token_hash_prefix="d" * 16,
        claim_count=3,
        claim_json={"worker_id": "lost-worker", "raw_url": "https://private.example/requeue"},
        completed_at=datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
            "failure_reason": "max_stalled_count_exceeded",
            "max_stalled_count": 3,
            "claim_count": 3,
            "previous_claim": {
                "claimed_by_worker": "lost-worker",
                "claim_token_hash_prefix": "d" * 16,
                "raw_url": "https://private.example/requeue",
            },
        },
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.requeue_failed_generated_crawler_automation_request(
        db,
        request_id=735,
        reviewer=" alice ",
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert row.request_status == "pending"
    assert row.claimed_by_worker is None
    assert row.claimed_at is None
    assert row.claim_expires_at is None
    assert row.claim_token_hash is None
    assert row.claim_token_hash_prefix is None
    assert row.claim_count == 0
    assert row.completed_at is None
    assert row.completion_status is None
    assert row.completion_json is None
    assert row.claim_json == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-metadata-v1",
        "reviewer": "alice",
        "requeued_at": "2026-05-21T13:00:00+00:00",
        "previous_status": "failed",
        "previous_claim_count": 3,
        "previous_completion": {
            "completed_at": "2026-05-21T12:10:00+00:00",
            "completion_status": "failed",
            "completion_profile": (
                "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1"
            ),
            "failure_reason": "max_stalled_count_exceeded",
            "max_stalled_count": 3,
        },
        "requeue_action": "failed_to_pending",
        "reset_claim_count": True,
        "execution_policy": {"launch_crawler": False},
    }
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1",
        "source": "generated_crawler_automation_requests",
        "requeue_result": "requeued",
        "request_id": 735,
        "reviewer": "alice",
        "requeued_at": "2026-05-21T13:00:00+00:00",
        "previous_status": "failed",
        "previous_claim_count": 3,
        "reset_claim_count": True,
        "request": {
            "request_id": 735,
            "run_key": "generated-crawler:schedule:script-55:run-705:status-active",
            "script_id": 55,
            "latest_run_id": 705,
            "automation_kind": "schedule",
            "automation_status": "schedule_candidate",
            "deployment_status": "active",
            "trigger": "active_script_periodic_run",
            "request_status": "pending",
            "requested_at": "2026-05-21T09:05:00+00:00",
        },
        "execution_policy": {"launch_crawler": False, "requeue_only": True, "reset_claim_count": True},
        "limitations": [
            "manual_requeue_only",
            "failed_request_only",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_request_claim",
            "not_worker_heartbeat_loop",
            "not_background_redrive_task",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "must-not-leak" not in dumped
    assert "lost-worker" not in dumped
    assert "d" * 16 not in dumped
    assert "d" * 64 not in dumped


def test_retry_requeue_failed_generated_crawler_automation_request_requeues_ready_without_resetting_claim_count() -> None:
    now = datetime(2026, 5, 21, 13, 0, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=781,
        run_key="generated-crawler:schedule:script-81:run-781:status-active",
        script_id=81,
        latest_run_id=781,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 5, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/retry"}, "script_source": "must-not-leak"},
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="e" * 64,
        claim_token_hash_prefix="e" * 16,
        claim_count=2,
        claim_json={"worker_id": "lost-worker", "raw_url": "https://private.example/retry"},
        completed_at=datetime(2026, 5, 21, 12, 30, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
            "summary": {"reason": "worker_failed", "error_type": "TimeoutError"},
        },
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.retry_requeue_failed_generated_crawler_automation_request(
        db,
        request_id=781,
        reviewer=" bob ",
        max_retry_count=3,
        initial_backoff_seconds=300,
        max_backoff_seconds=1800,
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert row.request_status == "pending"
    assert row.claimed_by_worker is None
    assert row.claimed_at is None
    assert row.claim_expires_at is None
    assert row.claim_token_hash is None
    assert row.claim_token_hash_prefix is None
    assert row.claim_count == 2
    assert row.completed_at is None
    assert row.completion_status is None
    assert row.completion_json is None
    assert row.claim_json["profile"] == (
        "celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-metadata-v1"
    )
    assert row.claim_json["reviewer"] == "bob"
    assert row.claim_json["retry_status"] == "retry_ready"
    assert row.claim_json["previous_claim_count"] == 2
    assert row.claim_json["preserved_claim_count"] == 2
    assert row.claim_json["reset_claim_count"] is False
    assert row.claim_json["requeue_action"] == "policy_checked_failed_to_pending_retry"
    assert row.claim_json["retry_policy"] == {
        "reference_model": "celery_airflow_argo_retry_backoff_policy",
        "max_retry_count": 3,
        "initial_backoff_seconds": 300,
        "max_backoff_seconds": 1800,
        "retryable_failure_reasons": ["worker_failed", "runtime_error", "timeout", "unknown_failure"],
        "manual_review_failure_reasons": [
            "max_stalled_count_exceeded",
            "schema_validation_failed",
            "quality_validation_failed",
        ],
        "computed_from_fields": [
            "generated_crawler_automation_requests.completion_json",
            "generated_crawler_automation_requests.completed_at",
            "generated_crawler_automation_requests.claim_count",
        ],
    }
    assert row.claim_json["retry_candidate_profile"]["retry_status"] == "retry_ready"
    assert row.claim_json["retry_candidate_profile"]["retry_action"] == "manual_requeue_candidate"
    assert row.claim_json["retry_candidate_profile"]["backoff_seconds"] == 600
    assert result["profile"] == "celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-v1"
    assert result["retry_requeue_result"] == "retry_requeued"
    assert result["request_id"] == 781
    assert result["reviewer"] == "bob"
    assert result["previous_status"] == "failed"
    assert result["previous_claim_count"] == 2
    assert result["preserved_claim_count"] == 2
    assert result["retry_status"] == "retry_ready"
    assert result["retry_policy"] == row.claim_json["retry_policy"]
    assert result["retry_candidate_profile"]["retry_status"] == "retry_ready"
    assert result["request"]["request_status"] == "pending"
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "retry_requeue_only": True,
        "policy_checked_retry": True,
        "reset_claim_count": False,
    }
    assert "policy_checked_retry_requeue_only" in result["limitations"]
    assert "retry_ready_only" in result["limitations"]
    assert "claim_count_preserved" in result["limitations"]
    dumped = json.dumps({"result": result, "claim_json": row.claim_json})
    assert "https://private.example" not in dumped
    assert "must-not-leak" not in dumped
    assert "lost-worker" not in dumped
    assert "e" * 16 not in dumped
    assert "e" * 64 not in dumped


def test_retry_requeue_failed_generated_crawler_automation_request_refuses_waiting_and_review_rows_without_mutation() -> None:
    now = datetime(2026, 5, 21, 13, 0, tzinfo=timezone.utc)
    waiting_row = SimpleNamespace(
        id=782,
        run_key="generated-crawler:sensor:script-82:run-782:status-ready",
        script_id=82,
        latest_run_id=782,
        automation_kind="sensor",
        automation_status="sensor_candidate",
        deployment_status="ready_for_review",
        trigger="trial_ready_sensor",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 5, tzinfo=timezone.utc),
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="f" * 64,
        claim_token_hash_prefix="f" * 16,
        claim_count=2,
        claim_json={"worker_id": "lost-worker"},
        completed_at=datetime(2026, 5, 21, 12, 58, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={"summary": {"reason": "runtime_error", "error_type": "RuntimeError"}},
    )
    review_row = SimpleNamespace(
        id=783,
        run_key="generated-crawler:repair:script-83:run-783:status-needs_repair",
        script_id=83,
        latest_run_id=783,
        automation_kind="repair",
        automation_status="repair_candidate",
        deployment_status="needs_repair",
        trigger="validation_blockers_present",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 5, tzinfo=timezone.utc),
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="g" * 64,
        claim_token_hash_prefix="g" * 16,
        claim_count=1,
        claim_json={"worker_id": "lost-worker"},
        completed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={"summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"}},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [waiting_row, review_row]})
    service = GeneratedScriptRunService()

    waiting_result = service.retry_requeue_failed_generated_crawler_automation_request(
        db,
        request_id=782,
        reviewer="carol",
        max_retry_count=3,
        initial_backoff_seconds=300,
        max_backoff_seconds=1800,
        now=now,
    )
    review_result = service.retry_requeue_failed_generated_crawler_automation_request(
        db,
        request_id=783,
        reviewer="carol",
        max_retry_count=3,
        initial_backoff_seconds=300,
        max_backoff_seconds=1800,
        now=now,
    )

    assert db.committed is False
    assert waiting_row.request_status == "failed"
    assert waiting_row.claim_token_hash == "f" * 64
    assert waiting_row.completed_at == datetime(2026, 5, 21, 12, 58, tzinfo=timezone.utc)
    assert review_row.request_status == "failed"
    assert review_row.claim_token_hash == "g" * 64
    assert review_row.completed_at == datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    assert waiting_result["retry_requeue_result"] == "not_retry_ready"
    assert waiting_result["retry_status"] == "retry_waiting"
    assert waiting_result["retry_candidate_profile"]["retry_after_seconds"] == 480
    assert review_result["retry_requeue_result"] == "not_retry_ready"
    assert review_result["retry_status"] == "manual_review_required"
    assert review_result["retry_candidate_profile"]["retry_action"] == "manual_review_before_requeue"


def test_retry_requeue_failed_generated_crawler_automation_request_rejects_invalid_policy_without_querying() -> None:
    service = GeneratedScriptRunService()
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: []})

    for kwargs, message in (
        ({"max_retry_count": 0}, "max_retry_count must be between 1 and 100"),
        ({"initial_backoff_seconds": 0}, "initial_backoff_seconds must be between 1 and 86400"),
        ({"max_backoff_seconds": 0}, "max_backoff_seconds must be between 1 and 86400"),
        (
            {"initial_backoff_seconds": 600, "max_backoff_seconds": 300},
            "max_backoff_seconds must be >= initial_backoff_seconds",
        ),
    ):
        try:
            service.retry_requeue_failed_generated_crawler_automation_request(
                db,
                request_id=781,
                reviewer="bob",
                **kwargs,
            )
        except ValueError as exc:
            assert str(exc) == message
        else:
            raise AssertionError("expected ValueError")

    assert db.queries == []


def test_retry_requeue_ready_generated_crawler_automation_requests_requeues_only_ready_rows() -> None:
    now = datetime(2026, 5, 21, 14, 0, tzinfo=timezone.utc)
    ready_row = SimpleNamespace(
        id=784,
        run_key="generated-crawler:schedule:script-84:run-784:status-active",
        script_id=84,
        latest_run_id=784,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 5, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/batch-ready"}, "script_source": "must-not-leak"},
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="h" * 64,
        claim_token_hash_prefix="h" * 16,
        claim_count=2,
        claim_json={"worker_id": "lost-worker", "raw_url": "https://private.example/batch-ready"},
        completed_at=datetime(2026, 5, 21, 13, 0, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={"summary": {"reason": "worker_failed", "error_type": "TimeoutError"}},
    )
    waiting_row = SimpleNamespace(
        id=785,
        run_key="generated-crawler:schedule:script-85:run-785:status-active",
        script_id=85,
        latest_run_id=785,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 6, tzinfo=timezone.utc),
        claimed_by_worker="waiting-worker",
        claimed_at=datetime(2026, 5, 21, 13, 50, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 13, 55, tzinfo=timezone.utc),
        claim_token_hash="i" * 64,
        claim_token_hash_prefix="i" * 16,
        claim_count=2,
        claim_json={"worker_id": "waiting-worker"},
        completed_at=datetime(2026, 5, 21, 13, 58, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={"summary": {"reason": "runtime_error", "error_type": "RuntimeError"}},
    )
    review_row = SimpleNamespace(
        id=786,
        run_key="generated-crawler:repair:script-86:run-786:status-needs_repair",
        script_id=86,
        latest_run_id=786,
        automation_kind="repair",
        automation_status="repair_candidate",
        deployment_status="needs_repair",
        trigger="validation_blockers_present",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 7, tzinfo=timezone.utc),
        claimed_by_worker="review-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="j" * 64,
        claim_token_hash_prefix="j" * 16,
        claim_count=1,
        claim_json={"worker_id": "review-worker"},
        completed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={"summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"}},
    )
    db = _GeneratedAutomationRequestDb(
        {GeneratedCrawlerAutomationRequest: [ready_row, waiting_row, review_row]}
    )
    service = GeneratedScriptRunService()

    result = service.retry_requeue_ready_generated_crawler_automation_requests(
        db,
        reviewer=" dana ",
        limit=3,
        max_retry_count=3,
        initial_backoff_seconds=300,
        max_backoff_seconds=1800,
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert ready_row.request_status == "pending"
    assert ready_row.claim_count == 2
    assert ready_row.claimed_by_worker is None
    assert ready_row.claim_token_hash is None
    assert ready_row.completion_json is None
    assert ready_row.claim_json["profile"] == (
        "rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-metadata-v1"
    )
    assert ready_row.claim_json["reviewer"] == "dana"
    assert ready_row.claim_json["preserved_claim_count"] == 2
    assert ready_row.claim_json["reset_claim_count"] is False
    assert ready_row.claim_json["retry_candidate_profile"]["retry_status"] == "retry_ready"
    assert waiting_row.request_status == "failed"
    assert waiting_row.claim_token_hash == "i" * 64
    assert waiting_row.completed_at == datetime(2026, 5, 21, 13, 58, tzinfo=timezone.utc)
    assert review_row.request_status == "failed"
    assert review_row.claim_token_hash == "j" * 64
    assert review_row.completed_at == datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    assert result["profile"] == (
        "rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1"
    )
    assert result["request_limit"] == 3
    assert result["sampled_failed_request_count"] == 3
    assert result["retry_requeue_ready_truncated"] is False
    assert result["retry_requeued_count"] == 1
    assert result["skipped_request_count"] == 2
    assert result["retry_status_counts"] == {
        "manual_review_required": 1,
        "retry_ready": 1,
        "retry_waiting": 1,
    }
    assert result["requeued_requests"][0]["request_id"] == 784
    assert result["requeued_requests"][0]["request_status"] == "pending"
    assert result["refused_request_profiles"][0]["request_id"] == 785
    assert result["refused_request_profiles"][0]["retry_status"] == "retry_waiting"
    assert result["refused_request_profiles"][1]["request_id"] == 786
    assert result["refused_request_profiles"][1]["retry_status"] == "manual_review_required"
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "retry_requeue_ready_batch": True,
        "policy_checked_retry": True,
        "reset_claim_count": False,
    }
    assert "bounded_retry_requeue_ready" in result["limitations"]
    assert "skip_locked_failed_scan" in result["limitations"]
    dumped = json.dumps({"result": result, "claim_json": ready_row.claim_json})
    assert "https://private.example" not in dumped
    assert "must-not-leak" not in dumped
    assert "lost-worker" not in dumped
    assert "waiting-worker" not in dumped
    assert "review-worker" not in dumped
    assert "h" * 16 not in dumped
    assert "h" * 64 not in dumped
    assert "i" * 64 not in dumped
    assert "j" * 64 not in dumped


def test_retry_requeue_ready_generated_crawler_automation_requests_filters_kind_and_commits_only_when_mutated() -> None:
    now = datetime(2026, 5, 21, 14, 0, tzinfo=timezone.utc)
    schedule_row = SimpleNamespace(
        id=787,
        automation_kind="schedule",
        request_status="failed",
        claim_count=1,
        completed_at=now - timedelta(hours=1),
        completion_status="failed",
        completion_json={"summary": {"reason": "worker_failed"}},
    )
    repair_row = SimpleNamespace(
        id=788,
        automation_kind="repair",
        request_status="failed",
        claim_count=1,
        completed_at=now - timedelta(hours=1),
        completion_status="failed",
        completion_json={"summary": {"reason": "worker_failed"}},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [schedule_row, repair_row]})
    service = GeneratedScriptRunService()

    result = service.retry_requeue_ready_generated_crawler_automation_requests(
        db,
        reviewer="dana",
        limit=20,
        automation_kind=" repair ",
        now=now,
    )

    assert db.committed is True
    assert schedule_row.request_status == "failed"
    assert repair_row.request_status == "pending"
    assert result["automation_kind_filter"] == "repair"
    assert result["sampled_failed_request_count"] == 1
    assert result["retry_requeued_count"] == 1
    assert result["execution_policy"]["automation_kind_filter"] == "repair"

    waiting_only_row = SimpleNamespace(
        id=789,
        automation_kind="schedule",
        request_status="failed",
        claim_count=1,
        completed_at=now - timedelta(minutes=1),
        completion_status="failed",
        completion_json={"summary": {"reason": "runtime_error"}},
    )
    db_without_ready = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [waiting_only_row]})
    waiting_result = service.retry_requeue_ready_generated_crawler_automation_requests(
        db_without_ready,
        reviewer="dana",
        limit=20,
        now=now,
    )

    assert db_without_ready.committed is False
    assert waiting_result["retry_requeued_count"] == 0


def test_retry_requeue_ready_generated_crawler_automation_requests_rejects_invalid_policy_without_querying() -> None:
    service = GeneratedScriptRunService()
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: []})

    for kwargs, message in (
        ({"max_retry_count": 0}, "max_retry_count must be between 1 and 100"),
        ({"initial_backoff_seconds": 0}, "initial_backoff_seconds must be between 1 and 86400"),
        ({"max_backoff_seconds": 0}, "max_backoff_seconds must be between 1 and 86400"),
        (
            {"initial_backoff_seconds": 600, "max_backoff_seconds": 300},
            "max_backoff_seconds must be >= initial_backoff_seconds",
        ),
    ):
        try:
            service.retry_requeue_ready_generated_crawler_automation_requests(
                db,
                reviewer="dana",
                **kwargs,
            )
        except ValueError as exc:
            assert str(exc) == message
        else:
            raise AssertionError("expected ValueError")

    assert db.queries == []


def test_requeue_dead_letter_generated_crawler_automation_requests_requeues_only_dead_letters() -> None:
    now = datetime(2026, 5, 21, 15, 0, tzinfo=timezone.utc)
    dead_letter_row = SimpleNamespace(
        id=790,
        run_key="generated-crawler:schedule:script-90:run-790:status-active",
        script_id=90,
        latest_run_id=790,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 5, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/dead-letter"}, "script_source": "must-not-leak"},
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="k" * 64,
        claim_token_hash_prefix="k" * 16,
        claim_count=4,
        claim_json={"worker_id": "lost-worker", "raw_url": "https://private.example/dead-letter"},
        completed_at=datetime(2026, 5, 21, 12, 30, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
            "failure_reason": "max_stalled_count_exceeded",
            "max_stalled_count": 3,
            "claim_count": 4,
            "previous_claim": {"claimed_by_worker": "lost-worker", "raw_url": "https://private.example/dead-letter"},
        },
    )
    ordinary_failed_row = SimpleNamespace(
        id=791,
        run_key="generated-crawler:repair:script-91:run-791:status-needs_repair",
        script_id=91,
        latest_run_id=791,
        automation_kind="repair",
        automation_status="repair_candidate",
        deployment_status="needs_repair",
        trigger="validation_blockers_present",
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 6, tzinfo=timezone.utc),
        claimed_by_worker="repair-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="l" * 64,
        claim_token_hash_prefix="l" * 16,
        claim_count=1,
        claim_json={"worker_id": "repair-worker"},
        completed_at=datetime(2026, 5, 21, 12, 45, tzinfo=timezone.utc),
        completion_status="failed",
        completion_json={"summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"}},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [dead_letter_row, ordinary_failed_row]})
    service = GeneratedScriptRunService()

    result = service.requeue_dead_letter_generated_crawler_automation_requests(
        db,
        reviewer=" erin ",
        limit=2,
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert dead_letter_row.request_status == "pending"
    assert dead_letter_row.claimed_by_worker is None
    assert dead_letter_row.claimed_at is None
    assert dead_letter_row.claim_expires_at is None
    assert dead_letter_row.claim_token_hash is None
    assert dead_letter_row.claim_token_hash_prefix is None
    assert dead_letter_row.claim_count == 0
    assert dead_letter_row.completed_at is None
    assert dead_letter_row.completion_status is None
    assert dead_letter_row.completion_json is None
    assert dead_letter_row.claim_json == {
        "profile": "rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-metadata-v1",
        "reviewer": "erin",
        "requeued_at": "2026-05-21T15:00:00+00:00",
        "previous_status": "failed",
        "previous_claim_count": 4,
        "previous_completion": {
            "completed_at": "2026-05-21T12:30:00+00:00",
            "completion_status": "failed",
            "completion_profile": (
                "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1"
            ),
            "failure_reason": "max_stalled_count_exceeded",
            "max_stalled_count": 3,
        },
        "requeue_action": "dead_letter_failed_to_pending",
        "reset_claim_count": True,
        "execution_policy": {"launch_crawler": False, "dead_letter_requeue": True},
    }
    assert ordinary_failed_row.request_status == "failed"
    assert ordinary_failed_row.claim_token_hash == "l" * 64
    assert result == {
        "profile": "rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 2,
        "reviewer": "erin",
        "requeued_at": "2026-05-21T15:00:00+00:00",
        "sampled_failed_request_count": 2,
        "dead_letter_requeue_truncated": False,
        "dead_letter_requeued_count": 1,
        "skipped_request_count": 1,
        "previous_claim_count_total": 5,
        "completion_profile_counts": {
            "missing_completion_profile": 1,
            "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1": 1,
        },
        "requeued_requests": [
            {
                "request_id": 790,
                "run_key": "generated-crawler:schedule:script-90:run-790:status-active",
                "script_id": 90,
                "latest_run_id": 790,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "pending",
                "requested_at": "2026-05-21T09:05:00+00:00",
            }
        ],
        "skipped_request_profiles": [
            {
                "request_id": 791,
                "automation_kind": "repair",
                "request_status": "failed",
                "completion_profile": "missing_completion_profile",
                "failure_reason": "schema_validation_failed",
                "skip_reason": "not_dead_letter_metadata",
            }
        ],
        "execution_policy": {
            "launch_crawler": False,
            "dead_letter_requeue_batch": True,
            "reset_claim_count": True,
        },
        "limitations": [
            "bounded_dead_letter_requeue",
            "skip_locked_failed_scan",
            "dead_letter_metadata_required",
            "failed_request_only",
            "claim_count_reset",
            "not_background_redrive_task",
            "not_bulk_redrive",
            "not_request_claim",
            "not_worker_lease",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }
    dumped = json.dumps({"result": result, "claim_json": dead_letter_row.claim_json})
    assert "https://private.example" not in dumped
    assert "must-not-leak" not in dumped
    assert "lost-worker" not in dumped
    assert "repair-worker" not in dumped
    assert "k" * 16 not in dumped
    assert "k" * 64 not in dumped
    assert "l" * 64 not in dumped


def test_requeue_dead_letter_generated_crawler_automation_requests_filters_kind_and_commits_only_when_mutated() -> None:
    now = datetime(2026, 5, 21, 15, 0, tzinfo=timezone.utc)
    schedule_row = SimpleNamespace(
        id=792,
        automation_kind="schedule",
        request_status="failed",
        claim_count=2,
        completed_at=now - timedelta(hours=1),
        completion_status="failed",
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
            "failure_reason": "max_stalled_count_exceeded",
        },
    )
    repair_row = SimpleNamespace(
        id=793,
        automation_kind="repair",
        request_status="failed",
        claim_count=3,
        completed_at=now - timedelta(hours=1),
        completion_status="failed",
        completion_json={
            "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
            "failure_reason": "max_stalled_count_exceeded",
        },
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [schedule_row, repair_row]})
    service = GeneratedScriptRunService()

    result = service.requeue_dead_letter_generated_crawler_automation_requests(
        db,
        reviewer="frank",
        limit=20,
        automation_kind=" repair ",
        now=now,
    )

    assert db.committed is True
    assert schedule_row.request_status == "failed"
    assert repair_row.request_status == "pending"
    assert result["automation_kind_filter"] == "repair"
    assert result["sampled_failed_request_count"] == 1
    assert result["dead_letter_requeued_count"] == 1
    assert result["execution_policy"]["automation_kind_filter"] == "repair"

    ordinary_failed_row = SimpleNamespace(
        id=794,
        automation_kind="schedule",
        request_status="failed",
        claim_count=1,
        completed_at=now - timedelta(minutes=10),
        completion_status="failed",
        completion_json={"summary": {"reason": "worker_failed"}},
    )
    db_without_dead_letters = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [ordinary_failed_row]})
    waiting_result = service.requeue_dead_letter_generated_crawler_automation_requests(
        db_without_dead_letters,
        reviewer="frank",
        limit=20,
        now=now,
    )

    assert db_without_dead_letters.committed is False
    assert ordinary_failed_row.request_status == "failed"
    assert waiting_result["dead_letter_requeued_count"] == 0
    assert waiting_result["skipped_request_count"] == 1


def test_requeue_dead_letter_generated_crawler_automation_requests_rejects_invalid_input_without_querying() -> None:
    service = GeneratedScriptRunService()
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: []})

    for kwargs, message in (
        ({"reviewer": " "}, "reviewer is required"),
        ({"reviewer": "erin", "automation_kind": "crawler"}, "automation_kind must be schedule, sensor, or repair"),
    ):
        try:
            service.requeue_dead_letter_generated_crawler_automation_requests(
                db,
                limit=20,
                **kwargs,
            )
        except ValueError as exc:
            assert str(exc) == message
        else:
            raise AssertionError("expected ValueError")

    assert db.queries == []


def test_claim_generated_crawler_automation_request_marks_pending_with_visibility_token_without_execution() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=701,
        run_key="generated-crawler:schedule:script-21:run-501:status-active",
        script_id=21,
        latest_run_id=501,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="pending",
        requested_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/article/1"}},
        claimed_by_worker=None,
        claimed_at=None,
        claim_expires_at=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claim_count=0,
        claim_json={},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.claim_generated_crawler_automation_request(
        db,
        request_id=701,
        worker_id=" worker-a ",
        visibility_timeout_seconds=45,
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert row.request_status == "claimed"
    assert row.claimed_by_worker == "worker-a"
    assert row.claimed_at == now
    assert row.claim_expires_at == datetime(2026, 5, 21, 12, 0, 45, tzinfo=timezone.utc)
    assert row.claim_count == 1
    claim_token = result["claim_token"]
    assert isinstance(claim_token, str)
    assert len(claim_token) >= 32
    assert row.claim_token_hash == hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    assert row.claim_token_hash_prefix == row.claim_token_hash[:16]
    assert claim_token not in json.dumps(row.claim_json)
    assert row.claim_json == {
        "profile": "temporal-sqs-inspired-generated-crawler-automation-request-claim-metadata-v1",
        "worker_id": "worker-a",
        "claimed_at": "2026-05-21T12:00:00+00:00",
        "claim_expires_at": "2026-05-21T12:00:45+00:00",
        "visibility_timeout_seconds": 45,
        "claim_token_hash_prefix": row.claim_token_hash_prefix,
        "claim_count": 1,
        "execution_policy": {"launch_crawler": False},
    }
    assert result == {
        "profile": "temporal-sqs-inspired-generated-crawler-automation-request-claim-v1",
        "source": "generated_crawler_automation_requests",
        "claim_status": "claimed",
        "request_id": 701,
        "worker_id": "worker-a",
        "visibility_timeout_seconds": 45,
        "claimed_at": "2026-05-21T12:00:00+00:00",
        "claim_expires_at": "2026-05-21T12:00:45+00:00",
        "claim_token": claim_token,
        "claim_token_hash_prefix": row.claim_token_hash_prefix,
        "request": {
            "request_id": 701,
            "run_key": "generated-crawler:schedule:script-21:run-501:status-active",
            "script_id": 21,
            "latest_run_id": 501,
            "automation_kind": "schedule",
            "automation_status": "schedule_candidate",
            "deployment_status": "active",
            "trigger": "active_script_periodic_run",
            "request_status": "claimed",
            "requested_at": "2026-05-21T10:00:00+00:00",
            "claimed_by_worker": "worker-a",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:00:45+00:00",
            "claim_token_hash_prefix": row.claim_token_hash_prefix,
            "claim_count": 1,
        },
        "execution_policy": {"launch_crawler": False, "claim_only": True},
        "limitations": [
            "claim_only",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat",
            "not_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped


def test_claim_generated_crawler_automation_request_rejects_non_pending_without_mutation() -> None:
    row = SimpleNamespace(
        id=702,
        run_key="generated-crawler:sensor:script-22:run-502:status-ready_for_review",
        script_id=22,
        latest_run_id=502,
        automation_kind="sensor",
        automation_status="sensor_candidate",
        deployment_status="ready_for_review",
        trigger="deployment_ready_for_manual_review",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 1, tzinfo=timezone.utc),
        request_json={},
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 21, 11, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 11, 5, tzinfo=timezone.utc),
        claim_token_hash="existing-hash",
        claim_token_hash_prefix="existing-hash"[:16],
        claim_count=1,
        claim_json={"worker_id": "worker-a"},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.claim_generated_crawler_automation_request(
        db,
        request_id=702,
        worker_id="worker-b",
        visibility_timeout_seconds=45,
        now=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
    )

    assert db.committed is False
    assert row.request_status == "claimed"
    assert row.claimed_by_worker == "worker-a"
    assert row.claim_token_hash == "existing-hash"
    assert result["claim_status"] == "not_claimable"
    assert result["claim_token"] is None
    assert result["request"]["request_status"] == "claimed"


def test_claim_next_generated_crawler_automation_request_claims_oldest_pending_without_execution() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    oldest_pending = SimpleNamespace(
        id=711,
        run_key="generated-crawler:schedule:script-31:run-601:status-active",
        script_id=31,
        latest_run_id=601,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="pending",
        requested_at=datetime(2026, 5, 21, 9, 0, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/oldest"}},
        claimed_by_worker=None,
        claimed_at=None,
        claim_expires_at=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claim_count=2,
        claim_json={},
    )
    newer_pending = SimpleNamespace(
        id=712,
        run_key="generated-crawler:schedule:script-32:run-602:status-active",
        script_id=32,
        latest_run_id=602,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="pending",
        requested_at=datetime(2026, 5, 21, 9, 1, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/newer"}},
        claimed_by_worker=None,
        claimed_at=None,
        claim_expires_at=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claim_count=0,
        claim_json={},
    )
    claimed = SimpleNamespace(
        id=713,
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 8, 0, tzinfo=timezone.utc),
    )
    failed = SimpleNamespace(
        id=714,
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 7, 0, tzinfo=timezone.utc),
    )
    db = _GeneratedAutomationRequestDb(
        {GeneratedCrawlerAutomationRequest: [oldest_pending, newer_pending, claimed, failed]}
    )
    service = GeneratedScriptRunService()

    result = service.claim_next_generated_crawler_automation_request(
        db,
        worker_id=" worker-a ",
        visibility_timeout_seconds=45,
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert oldest_pending.request_status == "claimed"
    assert oldest_pending.claimed_by_worker == "worker-a"
    assert oldest_pending.claimed_at == now
    assert oldest_pending.claim_expires_at == datetime(2026, 5, 21, 12, 0, 45, tzinfo=timezone.utc)
    assert oldest_pending.claim_count == 3
    assert newer_pending.request_status == "pending"
    claim_token = result["claim_token"]
    assert isinstance(claim_token, str)
    assert oldest_pending.claim_token_hash == hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    assert oldest_pending.claim_token_hash_prefix == oldest_pending.claim_token_hash[:16]
    assert claim_token not in json.dumps(oldest_pending.claim_json)
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1",
        "source": "generated_crawler_automation_requests",
        "claim_next_result": "claimed",
        "request_id": 711,
        "worker_id": "worker-a",
        "automation_kind_filter": None,
        "visibility_timeout_seconds": 45,
        "claimed_at": "2026-05-21T12:00:00+00:00",
        "claim_expires_at": "2026-05-21T12:00:45+00:00",
        "claim_token": claim_token,
        "claim_token_hash_prefix": oldest_pending.claim_token_hash_prefix,
        "request": {
            "request_id": 711,
            "run_key": "generated-crawler:schedule:script-31:run-601:status-active",
            "script_id": 31,
            "latest_run_id": 601,
            "automation_kind": "schedule",
            "automation_status": "schedule_candidate",
            "deployment_status": "active",
            "trigger": "active_script_periodic_run",
            "request_status": "claimed",
            "requested_at": "2026-05-21T09:00:00+00:00",
            "claimed_by_worker": "worker-a",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:00:45+00:00",
            "claim_token_hash_prefix": oldest_pending.claim_token_hash_prefix,
            "claim_count": 3,
        },
        "execution_policy": {"launch_crawler": False, "claim_next_only": True},
        "limitations": [
            "claim_next_only",
            "bounded_pending_scan",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "not_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "claim_token_returned_once",
            "claim_token_hash_only_persisted",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped


def test_claim_next_generated_crawler_automation_request_returns_no_pending_without_commit() -> None:
    row = SimpleNamespace(
        id=721,
        request_status="failed",
        requested_at=datetime(2026, 5, 21, 9, 0, tzinfo=timezone.utc),
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.claim_next_generated_crawler_automation_request(
        db,
        worker_id="worker-a",
        visibility_timeout_seconds=45,
        now=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
    )

    assert db.committed is False
    assert result["claim_next_result"] == "no_pending_request"
    assert result["request_id"] is None
    assert result["automation_kind_filter"] is None
    assert result["claim_token"] is None
    assert result["request"] is None


def test_claim_next_generated_crawler_automation_request_filters_pending_by_automation_kind() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    schedule_row = SimpleNamespace(
        id=733,
        run_key="generated-crawler:schedule:script-35:run-605:status-active",
        script_id=35,
        latest_run_id=605,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="pending",
        requested_at=datetime(2026, 5, 21, 8, 0, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/schedule"}},
        claimed_by_worker=None,
        claimed_at=None,
        claim_expires_at=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claim_count=0,
        claim_json={},
    )
    repair_row = SimpleNamespace(
        id=734,
        run_key="generated-crawler:repair:script-36:run-606:status-needs_repair",
        script_id=36,
        latest_run_id=606,
        automation_kind="repair",
        automation_status="repair_candidate",
        deployment_status="needs_repair",
        trigger="validation_blockers_present",
        request_status="pending",
        requested_at=datetime(2026, 5, 21, 9, 0, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/repair"}},
        claimed_by_worker=None,
        claimed_at=None,
        claim_expires_at=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claim_count=0,
        claim_json={},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [schedule_row, repair_row]})
    service = GeneratedScriptRunService()

    result = service.claim_next_generated_crawler_automation_request(
        db,
        worker_id="repair-worker",
        automation_kind=" repair ",
        visibility_timeout_seconds=45,
        now=now,
    )

    assert db.committed is True
    assert schedule_row.request_status == "pending"
    assert repair_row.request_status == "claimed"
    assert repair_row.claimed_by_worker == "repair-worker"
    assert result["claim_next_result"] == "claimed"
    assert result["request_id"] == 734
    assert result["automation_kind_filter"] == "repair"
    assert result["request"]["automation_kind"] == "repair"
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "claim_next_only": True,
        "automation_kind_filter": "repair",
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped


def test_claim_next_generated_crawler_automation_request_filters_pending_by_automation_status() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    generic_repair = SimpleNamespace(
        id=735,
        run_key="generated-crawler:repair:script-36:run-606:status-needs_repair",
        script_id=36,
        latest_run_id=606,
        automation_kind="repair",
        automation_status="repair_candidate",
        deployment_status="needs_repair",
        trigger="validation_blockers_present",
        request_status="pending",
        requested_at=datetime(2026, 5, 21, 8, 0, tzinfo=timezone.utc),
        request_json={},
        claimed_by_worker=None,
        claimed_at=None,
        claim_expires_at=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claim_count=0,
        claim_json={},
    )
    selector_repair = SimpleNamespace(
        id=736,
        run_key="generated-site-crawler-selector-drift-repair:crawler-12:run-606:schema-v1:selector-v1",
        script_id=36,
        latest_run_id=606,
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
        deployment_status="needs_repair",
        trigger="generated_site_crawler_payload_selector_drift",
        request_status="pending",
        requested_at=datetime(2026, 5, 21, 9, 0, tzinfo=timezone.utc),
        request_json={},
        claimed_by_worker=None,
        claimed_at=None,
        claim_expires_at=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claim_count=0,
        claim_json={},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [generic_repair, selector_repair]})
    service = GeneratedScriptRunService()

    result = service.claim_next_generated_crawler_automation_request(
        db,
        worker_id="repair-worker",
        automation_kind="repair",
        automation_status=" selector_drift_repair_candidate ",
        visibility_timeout_seconds=45,
        now=now,
    )

    assert db.committed is True
    assert generic_repair.request_status == "pending"
    assert selector_repair.request_status == "claimed"
    assert result["claim_next_result"] == "claimed"
    assert result["request_id"] == 736
    assert result["automation_kind_filter"] == "repair"
    assert result["automation_status_filter"] == "selector_drift_repair_candidate"
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "claim_next_only": True,
        "automation_kind_filter": "repair",
        "automation_status_filter": "selector_drift_repair_candidate",
    }


def test_complete_generated_crawler_automation_request_closes_claim_with_token_without_execution() -> None:
    claim_token = "worker-claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    now = datetime(2026, 5, 21, 12, 3, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=703,
        run_key="generated-crawler:schedule:script-23:run-503:status-active",
        script_id=23,
        latest_run_id=503,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 2, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/article/2"}},
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=1,
        claim_json={"worker_id": "worker-a"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.complete_generated_crawler_automation_request(
        db,
        request_id=703,
        worker_id=" worker-a ",
        claim_token=claim_token,
        completion_status="completed",
        completion_summary={
            "saved_record_count": 0,
            "crawl_job_id": 55,
            "frontier_job_created": True,
            "raw_url": "https://private.example/article/2",
        },
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert row.request_status == "completed"
    assert row.completed_at == now
    assert row.completion_status == "completed"
    assert row.completion_json == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
        "worker_id": "worker-a",
        "completion_status": "completed",
        "completed_at": "2026-05-21T12:03:00+00:00",
        "claim_token_hash_prefix": claim_token_hash[:16],
        "claim_count": 1,
        "summary": {"crawl_job_id": 55, "frontier_job_created": True, "saved_record_count": 0},
        "execution_policy": {"launch_crawler": False},
    }
    assert claim_token not in json.dumps(row.completion_json)
    assert "https://private.example" not in json.dumps(row.completion_json)
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1",
        "source": "generated_crawler_automation_requests",
        "completion_result": "completed",
        "request_id": 703,
        "worker_id": "worker-a",
        "completion_status": "completed",
        "completed_at": "2026-05-21T12:03:00+00:00",
        "claim_token_hash_prefix": claim_token_hash[:16],
        "request": {
            "request_id": 703,
            "run_key": "generated-crawler:schedule:script-23:run-503:status-active",
            "script_id": 23,
            "latest_run_id": 503,
            "automation_kind": "schedule",
            "automation_status": "schedule_candidate",
            "deployment_status": "active",
            "trigger": "active_script_periodic_run",
            "request_status": "completed",
            "requested_at": "2026-05-21T10:02:00+00:00",
            "claimed_by_worker": "worker-a",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:05:00+00:00",
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claim_count": 1,
            "completed_at": "2026-05-21T12:03:00+00:00",
            "completion_status": "completed",
        },
        "execution_policy": {"launch_crawler": False, "completion_only": True},
        "limitations": [
            "completion_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat",
            "not_claim_renewal",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert claim_token not in dumped
    assert "https://private.example" not in dumped


def test_complete_generated_crawler_automation_request_rejects_bad_token_without_mutation() -> None:
    claim_token = "worker-claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=704,
        run_key="generated-crawler:repair:script-24:run-504:status-needs_repair",
        script_id=24,
        latest_run_id=504,
        automation_kind="repair",
        automation_status="repair_candidate",
        deployment_status="needs_repair",
        trigger="repair_needed",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 3, tzinfo=timezone.utc),
        request_json={},
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=1,
        claim_json={"worker_id": "worker-a"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.complete_generated_crawler_automation_request(
        db,
        request_id=704,
        worker_id="worker-a",
        claim_token="wrong-token",
        completion_status="completed",
        now=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
    )

    assert db.committed is False
    assert row.request_status == "claimed"
    assert row.completed_at is None
    assert row.completion_status is None
    assert row.completion_json is None
    assert result["completion_result"] == "claim_token_mismatch"
    assert result["completion_status"] is None
    assert result["request"]["request_status"] == "claimed"
    assert result["claim_token_hash_prefix"] == claim_token_hash[:16]


def test_heartbeat_generated_crawler_automation_request_records_progress_without_execution() -> None:
    claim_token = "worker-heartbeat-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    now = datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=731,
        run_key="generated-crawler:schedule:script-33:run-603:status-active",
        script_id=33,
        latest_run_id=603,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/heartbeat"}},
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=1,
        claim_json={"worker_id": "worker-a", "raw_url": "https://private.example/heartbeat"},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.heartbeat_generated_crawler_automation_request(
        db,
        request_id=731,
        worker_id=" worker-a ",
        claim_token=claim_token,
        worker_stage=" saving ",
        progress_summary={
            "saved_record_count": 2,
            "error_type": "ignored",
            "raw_url": "https://private.example/must-not-leak",
            "note": "x" * 200,
        },
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert row.request_status == "claimed"
    assert row.claimed_by_worker == "worker-a"
    assert row.claim_token_hash == claim_token_hash
    assert row.claim_json == {
        "profile": "temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-metadata-v1",
        "worker_id": "worker-a",
        "worker_stage": "saving",
        "heartbeat_at": "2026-05-21T12:02:00+00:00",
        "claim_token_hash_prefix": claim_token_hash[:16],
        "claim_count": 1,
        "previous_claim": {
            "claimed_by_worker": "worker-a",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:05:00+00:00",
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claim_count": 1,
        },
        "progress_summary": {"error_type": "ignored", "saved_record_count": 2},
        "execution_policy": {"launch_crawler": False},
    }
    assert result == {
        "profile": "temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-v1",
        "source": "generated_crawler_automation_requests",
        "heartbeat_result": "recorded",
        "request_id": 731,
        "worker_id": "worker-a",
        "worker_stage": "saving",
        "heartbeat_at": "2026-05-21T12:02:00+00:00",
        "claim_token_hash_prefix": claim_token_hash[:16],
        "progress_summary": {"error_type": "ignored", "saved_record_count": 2},
        "request": {
            "request_id": 731,
            "run_key": "generated-crawler:schedule:script-33:run-603:status-active",
            "script_id": 33,
            "latest_run_id": 603,
            "automation_kind": "schedule",
            "automation_status": "schedule_candidate",
            "deployment_status": "active",
            "trigger": "active_script_periodic_run",
            "request_status": "claimed",
            "requested_at": "2026-05-21T10:00:00+00:00",
            "claimed_by_worker": "worker-a",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:05:00+00:00",
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claim_count": 1,
        },
        "execution_policy": {"launch_crawler": False, "heartbeat_only": True},
        "limitations": [
            "heartbeat_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "compact_progress_only",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_background_heartbeat_loop",
            "not_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "must-not-leak" not in dumped


def test_heartbeat_generated_crawler_automation_request_rejects_bad_token_without_mutation() -> None:
    claim_token_hash = hashlib.sha256("correct-token".encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=732,
        run_key="generated-crawler:schedule:script-34:run-604:status-active",
        script_id=34,
        latest_run_id=604,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=1,
        claim_json={"worker_id": "worker-a"},
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.heartbeat_generated_crawler_automation_request(
        db,
        request_id=732,
        worker_id="worker-a",
        claim_token="wrong-token",
        worker_stage="fetching",
        now=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
    )

    assert db.committed is False
    assert row.claim_json == {"worker_id": "worker-a"}
    assert result["heartbeat_result"] == "claim_token_mismatch"
    assert result["progress_summary"] == {}


def test_renew_generated_crawler_automation_request_extends_claim_with_token_without_execution() -> None:
    claim_token = "worker-renewal-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    now = datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=705,
        run_key="generated-crawler:schedule:script-25:run-505:status-active",
        script_id=25,
        latest_run_id=505,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 5, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/renew"}},
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=3,
        claim_json={"worker_id": "worker-a", "raw_url": "https://private.example/renew"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.renew_generated_crawler_automation_request(
        db,
        request_id=705,
        worker_id=" worker-a ",
        claim_token=claim_token,
        visibility_timeout_seconds=300,
        now=now,
    )

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert row.request_status == "claimed"
    assert row.claimed_by_worker == "worker-a"
    assert row.claimed_at == datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    assert row.claim_expires_at == datetime(2026, 5, 21, 12, 7, tzinfo=timezone.utc)
    assert row.claim_token_hash == claim_token_hash
    assert row.claim_token_hash_prefix == claim_token_hash[:16]
    assert row.claim_count == 3
    assert row.claim_json == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-metadata-v1",
        "worker_id": "worker-a",
        "renewed_at": "2026-05-21T12:02:00+00:00",
        "previous_claim": {
            "claimed_by_worker": "worker-a",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:05:00+00:00",
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claim_count": 3,
        },
        "claim_expires_at": "2026-05-21T12:07:00+00:00",
        "visibility_timeout_seconds": 300,
        "claim_token_hash_prefix": claim_token_hash[:16],
        "claim_count": 3,
        "execution_policy": {"launch_crawler": False},
    }
    assert claim_token not in json.dumps(row.claim_json)
    assert "https://private.example" not in json.dumps(row.claim_json)
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1",
        "source": "generated_crawler_automation_requests",
        "renewal_result": "renewed",
        "request_id": 705,
        "worker_id": "worker-a",
        "visibility_timeout_seconds": 300,
        "renewed_at": "2026-05-21T12:02:00+00:00",
        "claim_expires_at": "2026-05-21T12:07:00+00:00",
        "claim_token_hash_prefix": claim_token_hash[:16],
        "request": {
            "request_id": 705,
            "run_key": "generated-crawler:schedule:script-25:run-505:status-active",
            "script_id": 25,
            "latest_run_id": 505,
            "automation_kind": "schedule",
            "automation_status": "schedule_candidate",
            "deployment_status": "active",
            "trigger": "active_script_periodic_run",
            "request_status": "claimed",
            "requested_at": "2026-05-21T10:05:00+00:00",
            "claimed_by_worker": "worker-a",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:07:00+00:00",
            "claim_token_hash_prefix": claim_token_hash[:16],
            "claim_count": 3,
        },
        "execution_policy": {"launch_crawler": False, "renewal_only": True},
        "limitations": [
            "renewal_only",
            "claim_token_required",
            "claim_token_hash_only_verified",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "not_background_claim_renewal",
            "not_completion_protocol",
            "not_auto_script_promotion",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert claim_token not in dumped
    assert "https://private.example" not in dumped


def test_renew_generated_crawler_automation_request_rejects_expired_claim_without_mutation() -> None:
    claim_token = "worker-renewal-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=706,
        run_key="generated-crawler:sensor:script-26:run-506:status-ready_for_review",
        script_id=26,
        latest_run_id=506,
        automation_kind="sensor",
        automation_status="sensor_candidate",
        deployment_status="ready_for_review",
        trigger="deployment_ready_for_manual_review",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 6, tzinfo=timezone.utc),
        request_json={},
        claimed_by_worker="worker-a",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claim_count=1,
        claim_json={"worker_id": "worker-a"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.renew_generated_crawler_automation_request(
        db,
        request_id=706,
        worker_id="worker-a",
        claim_token=claim_token,
        visibility_timeout_seconds=120,
        now=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
    )

    assert db.committed is False
    assert row.claim_expires_at == datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc)
    assert row.claim_json == {"worker_id": "worker-a"}
    assert result["renewal_result"] == "claim_expired"
    assert result["claim_expires_at"] == "2026-05-21T12:01:00+00:00"
    assert result["request"]["request_status"] == "claimed"


def test_reclaim_stale_generated_crawler_automation_requests_requeues_expired_claims_without_execution() -> None:
    now = datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc)
    expired = SimpleNamespace(
        id=705,
        run_key="generated-crawler:schedule:script-25:run-505:status-active",
        script_id=25,
        latest_run_id=505,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 5, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/stale"}},
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="secret-hash",
        claim_token_hash_prefix="secret-hash"[:16],
        claim_count=2,
        claim_json={"worker_id": "lost-worker", "raw_url": "https://private.example/stale"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    unexpired = SimpleNamespace(
        id=706,
        run_key="generated-crawler:sensor:script-26:run-506:status-ready_for_review",
        script_id=26,
        latest_run_id=506,
        automation_kind="sensor",
        automation_status="sensor_candidate",
        deployment_status="ready_for_review",
        trigger="deployment_ready_for_manual_review",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 6, tzinfo=timezone.utc),
        request_json={},
        claimed_by_worker="active-worker",
        claimed_at=datetime(2026, 5, 21, 12, 8, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 20, tzinfo=timezone.utc),
        claim_token_hash="active-hash",
        claim_token_hash_prefix="active-hash"[:16],
        claim_count=1,
        claim_json={"worker_id": "active-worker"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [expired, unexpired]})
    service = GeneratedScriptRunService()

    result = service.reclaim_stale_generated_crawler_automation_requests(db, limit=10, now=now)

    assert db.committed is True
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert expired.request_status == "pending"
    assert expired.claimed_by_worker is None
    assert expired.claimed_at is None
    assert expired.claim_expires_at is None
    assert expired.claim_token_hash is None
    assert expired.claim_token_hash_prefix is None
    assert expired.claim_count == 2
    assert expired.claim_json == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-metadata-v1",
        "reclaimed_at": "2026-05-21T12:10:00+00:00",
        "previous_claim": {
            "claimed_by_worker": "lost-worker",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:05:00+00:00",
            "claim_token_hash_prefix": "secret-hash"[:16],
            "claim_count": 2,
        },
        "reclaim_action": "requeue_pending",
        "max_stalled_count": 3,
        "execution_policy": {"launch_crawler": False},
    }
    assert unexpired.request_status == "claimed"
    assert unexpired.claimed_by_worker == "active-worker"
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1",
        "source": "generated_crawler_automation_requests",
        "reclaim_limit": 10,
        "max_stalled_count": 3,
        "reclaimed_request_count": 1,
        "dead_lettered_request_count": 0,
        "expired_claim_count": 1,
        "reclaim_truncated": False,
        "requests": [
            {
                "request_id": 705,
                "run_key": "generated-crawler:schedule:script-25:run-505:status-active",
                "script_id": 25,
                "latest_run_id": 505,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "pending",
                "requested_at": "2026-05-21T10:05:00+00:00",
                "claimed_by_worker": None,
                "claimed_at": None,
                "claim_expires_at": None,
                "claim_token_hash_prefix": None,
                "claim_count": 2,
                "completed_at": None,
                "completion_status": None,
            }
        ],
        "execution_policy": {
            "launch_crawler": False,
            "stale_claim_reclaim_only": True,
            "dead_letter_on_max_stalled": True,
        },
        "limitations": [
            "bounded_reclaim",
            "stale_claim_reclaim_only",
            "max_stalled_policy",
            "not_background_reclaim_scheduler",
            "not_claim_renewal",
            "not_worker_heartbeat",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "secret-hash" not in dumped


def test_reclaim_stale_generated_crawler_automation_requests_dead_letters_over_max_stalled_without_execution() -> None:
    now = datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc)
    over_stalled = SimpleNamespace(
        id=709,
        run_key="generated-crawler:schedule:script-29:run-509:status-active",
        script_id=29,
        latest_run_id=509,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 9, tzinfo=timezone.utc),
        request_json={"candidate": {"url": "https://private.example/dead-letter"}},
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
        claim_token_hash="b" * 64,
        claim_token_hash_prefix="b" * 16,
        claim_count=3,
        claim_json={"worker_id": "lost-worker", "raw_url": "https://private.example/dead-letter"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    under_stalled = SimpleNamespace(
        id=710,
        run_key="generated-crawler:repair:script-30:run-510:status-needs_repair",
        script_id=30,
        latest_run_id=510,
        automation_kind="repair",
        automation_status="repair_candidate",
        deployment_status="needs_repair",
        trigger="validation_blockers_present",
        request_status="claimed",
        requested_at=datetime(2026, 5, 21, 10, 10, tzinfo=timezone.utc),
        request_json={},
        claimed_by_worker="lost-worker",
        claimed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
        claim_expires_at=datetime(2026, 5, 21, 12, 6, tzinfo=timezone.utc),
        claim_token_hash="c" * 64,
        claim_token_hash_prefix="c" * 16,
        claim_count=2,
        claim_json={"worker_id": "lost-worker"},
        completed_at=None,
        completion_status=None,
        completion_json=None,
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [over_stalled, under_stalled]})
    service = GeneratedScriptRunService()

    result = service.reclaim_stale_generated_crawler_automation_requests(
        db,
        limit=10,
        max_stalled_count=3,
        now=now,
    )

    assert db.committed is True
    assert over_stalled.request_status == "failed"
    assert over_stalled.claimed_by_worker is None
    assert over_stalled.claimed_at is None
    assert over_stalled.claim_expires_at is None
    assert over_stalled.claim_token_hash is None
    assert over_stalled.claim_token_hash_prefix is None
    assert over_stalled.completed_at == now
    assert over_stalled.completion_status == "failed"
    assert over_stalled.claim_json == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-metadata-v1",
        "reclaimed_at": "2026-05-21T12:10:00+00:00",
        "previous_claim": {
            "claimed_by_worker": "lost-worker",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:05:00+00:00",
            "claim_token_hash_prefix": "b" * 16,
            "claim_count": 3,
        },
        "reclaim_action": "dead_letter_failed",
        "max_stalled_count": 3,
        "execution_policy": {"launch_crawler": False},
    }
    assert over_stalled.completion_json == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
        "completion_status": "failed",
        "completed_at": "2026-05-21T12:10:00+00:00",
        "failure_reason": "max_stalled_count_exceeded",
        "max_stalled_count": 3,
        "claim_count": 3,
        "previous_claim": {
            "claimed_by_worker": "lost-worker",
            "claimed_at": "2026-05-21T12:00:00+00:00",
            "claim_expires_at": "2026-05-21T12:05:00+00:00",
            "claim_token_hash_prefix": "b" * 16,
            "claim_count": 3,
        },
        "execution_policy": {"launch_crawler": False},
    }
    assert under_stalled.request_status == "pending"
    assert under_stalled.completed_at is None
    assert under_stalled.completion_status is None
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1",
        "source": "generated_crawler_automation_requests",
        "reclaim_limit": 10,
        "max_stalled_count": 3,
        "reclaimed_request_count": 1,
        "dead_lettered_request_count": 1,
        "expired_claim_count": 2,
        "reclaim_truncated": False,
        "requests": [
            {
                "request_id": 709,
                "run_key": "generated-crawler:schedule:script-29:run-509:status-active",
                "script_id": 29,
                "latest_run_id": 509,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "failed",
                "requested_at": "2026-05-21T10:09:00+00:00",
                "claimed_by_worker": None,
                "claimed_at": None,
                "claim_expires_at": None,
                "claim_token_hash_prefix": None,
                "claim_count": 3,
                "completed_at": "2026-05-21T12:10:00+00:00",
                "completion_status": "failed",
            },
            {
                "request_id": 710,
                "run_key": "generated-crawler:repair:script-30:run-510:status-needs_repair",
                "script_id": 30,
                "latest_run_id": 510,
                "automation_kind": "repair",
                "automation_status": "repair_candidate",
                "deployment_status": "needs_repair",
                "trigger": "validation_blockers_present",
                "request_status": "pending",
                "requested_at": "2026-05-21T10:10:00+00:00",
                "claimed_by_worker": None,
                "claimed_at": None,
                "claim_expires_at": None,
                "claim_token_hash_prefix": None,
                "claim_count": 2,
                "completed_at": None,
                "completion_status": None,
            },
        ],
        "execution_policy": {
            "launch_crawler": False,
            "stale_claim_reclaim_only": True,
            "dead_letter_on_max_stalled": True,
        },
        "limitations": [
            "bounded_reclaim",
            "stale_claim_reclaim_only",
            "max_stalled_policy",
            "not_background_reclaim_scheduler",
            "not_claim_renewal",
            "not_worker_heartbeat",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "b" * 64 not in dumped
    assert "c" * 64 not in dumped


def test_reclaim_stale_generated_crawler_automation_requests_skips_unexpired_and_terminal_rows() -> None:
    now = datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            id=707,
            run_key="generated-crawler:schedule:script-27:run-507:status-active",
            script_id=27,
            latest_run_id=507,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="claimed",
            requested_at=datetime(2026, 5, 21, 10, 7, tzinfo=timezone.utc),
            request_json={},
            claimed_by_worker="active-worker",
            claimed_at=datetime(2026, 5, 21, 12, 9, tzinfo=timezone.utc),
            claim_expires_at=datetime(2026, 5, 21, 12, 20, tzinfo=timezone.utc),
            claim_token_hash="active-hash",
            claim_token_hash_prefix="active-hash"[:16],
            claim_count=1,
            claim_json={"worker_id": "active-worker"},
            completed_at=None,
            completion_status=None,
            completion_json=None,
        ),
        SimpleNamespace(
            id=708,
            run_key="generated-crawler:repair:script-28:run-508:status-needs_repair",
            script_id=28,
            latest_run_id=508,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="repair_needed",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 10, 8, tzinfo=timezone.utc),
            request_json={},
            claimed_by_worker="old-worker",
            claimed_at=datetime(2026, 5, 21, 11, 0, tzinfo=timezone.utc),
            claim_expires_at=datetime(2026, 5, 21, 11, 5, tzinfo=timezone.utc),
            claim_token_hash="old-hash",
            claim_token_hash_prefix="old-hash"[:16],
            claim_count=1,
            claim_json={"worker_id": "old-worker"},
            completed_at=datetime(2026, 5, 21, 11, 1, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.reclaim_stale_generated_crawler_automation_requests(db, limit=10, now=now)

    assert db.committed is False
    assert rows[0].request_status == "claimed"
    assert rows[0].claimed_by_worker == "active-worker"
    assert rows[1].request_status == "failed"
    assert rows[1].claimed_by_worker == "old-worker"
    assert result["reclaimed_request_count"] == 0
    assert result["expired_claim_count"] == 0
    assert result["requests"] == []


def test_serialize_generated_script_run_summary_includes_useful_text_digest_repair_hint() -> None:
    row = SimpleNamespace(
        id=79,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": "expected_useful_text_digest",
                                "expected": "expected-digest",
                                "actual": "wrong-digest",
                                "passed": False,
                            }
                        ]
                    },
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    assert result["benchmark_quality_summary"] == {
        "expectation_count": 1,
        "passed_expectation_count": 0,
        "failed_expectation_count": 1,
        "pass_rate": 0.0,
        "metric_result_limit": 10,
        "metric_result_count": 1,
        "metric_result_total_count": 1,
        "metric_result_truncated": False,
        "metric_results": [
            {
                "metric": "expected_useful_text_digest",
                "expectation_count": 1,
                "passed_expectation_count": 0,
                "failed_expectation_count": 1,
                "pass_rate": 0.0,
                "expected_values": ["expected-digest"],
                "actual_values": ["wrong-digest"],
                "actual_count": 1,
                "missing_actual_count": 0,
                "failed_url_count": 1,
                "failed_url_preview_limit": 5,
                "failed_url_preview_count": 1,
                "failed_url_preview_truncated": False,
                "failed_urls": ["https://example.com/article/1"],
                "failed_example_preview_limit": 5,
                "failed_example_preview_count": 1,
                "failed_example_preview_truncated": False,
                "failed_examples": [
                    {
                        "url": "https://example.com/article/1",
                        "expected": "expected-digest",
                        "actual": "wrong-digest",
                    }
                ],
                "repair_hint": {
                    "profile": "guardrails-inspired-benchmark-quality-repair-v1",
                    "target": "readable_text_extraction.readability_signal.useful_text_signature.digest",
                    "instruction": (
                        "Adjust selectors or save policy so the normalized useful text matches the expected "
                        "benchmark digest instead of template or unrelated content."
                    ),
                },
            }
        ],
        "metric_limit": 10,
        "metric_count": 1,
        "metric_total_count": 1,
        "metric_truncated": False,
        "metrics": ["expected_useful_text_digest"],
        "failed_count": 1,
        "failed_metric_limit": 10,
        "failed_metric_count": 1,
        "failed_metric_total_count": 1,
        "failed_metric_truncated": False,
        "failed_metrics": ["expected_useful_text_digest"],
    }


def test_serialize_generated_script_run_summary_includes_benchmark_score_pass_rate() -> None:
    row = SimpleNamespace(
        id=78,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "benchmark_score": {
                "total": 4,
                "passed": 3,
                "failed": 1,
                "status": "needs_review",
                "reason": "benchmark_expectations_failed",
            },
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    assert result["benchmark_score_summary"] == {
        "total": 4,
        "passed": 3,
        "failed": 1,
        "pass_rate": 0.75,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }


def test_serialize_generated_script_run_summary_includes_functional_correctness_summary() -> None:
    row = SimpleNamespace(
        id=79,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="benchmark_expectations_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "benchmark_score": {
                "total": 5,
                "passed": 3,
                "failed": 2,
                "status": "needs_review",
                "reason": "benchmark_expectations_failed",
            },
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    assert result["functional_correctness_summary"] == {
        "benchmark_task_count": 5,
        "passed_task_count": 3,
        "failed_task_count": 2,
        "task_pass_rate": 0.6,
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }


def test_serialize_generated_script_run_summary_includes_platform_storage_summary() -> None:
    row = SimpleNamespace(
        id=80,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="mixed_trial_results",
        samples_json=[{"url": "https://example.com/article/1"}],
        sample_summaries_json=[{"summary": "Article sample"}],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "benchmark_dataset_id": 44,
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {"capture_id": 101, "capture_kind": "get"},
                },
                {
                    "url": "https://example.com/article/2",
                    "success": False,
                    "error_kind": "RuntimeError",
                    "error": "boom",
                },
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run_summary(row)

    assert result["platform_storage_summary"] == {
        "profile": "apify-inspired-generated-run-v1",
        "input_store": "generated_script_runs.samples_json",
        "metadata_store": "generated_script_runs.profile_generation_evaluation_lineage_json",
        "result_sink": "generated_script_runs.evaluation_json.trial_results",
        "default_dataset": {
            "source": "evaluation.trial_results",
            "item_count": 2,
            "successful_item_count": 1,
            "failed_item_count": 1,
            "capture_result_count": 1,
            "capture_kinds": ["get"],
        },
        "default_key_value_store": {
            "sample_count": 1,
            "sample_summary_count": 1,
            "profile_present": True,
            "generation_present": True,
            "evaluation_present": True,
            "lineage_present": True,
        },
        "default_request_queue": {
            "source": "benchmark_dataset",
            "benchmark_dataset_id": 44,
            "request_count": 2,
        },
    }


def test_serialize_generated_script_run_includes_platform_storage_summary() -> None:
    row = SimpleNamespace(
        id=81,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="mixed_trial_results",
        samples_json=[{"url": "https://example.com/article/1"}],
        sample_summaries_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "capture_kind": "post",
                    "capture_id": 202,
                }
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    assert result["platform_storage_summary"]["default_request_queue"] == {
        "source": "inline_trial_urls",
        "benchmark_dataset_id": None,
        "request_count": 1,
    }
    assert result["platform_storage_summary"]["default_dataset"]["capture_kinds"] == ["post"]


def test_serialize_generated_script_run_includes_compact_pipeline_lineage_summary() -> None:
    row = SimpleNamespace(
        id=82,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="mixed_trial_results",
        samples_json=[
            {"url": "https://example.com/article/1"},
            {"url": "https://example.com/article/2"},
        ],
        sample_summaries_json=[{"summary": "Article sample"}],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate", "generated_spec": {"spec_version": "2026-05-16.1"}},
        evaluation_json={
            "stage": "evaluate",
            "benchmark_dataset_id": 44,
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {"capture_id": 101, "capture_kind": "get"},
                },
                {
                    "url": "https://example.com/article/2",
                    "success": False,
                    "error_kind": "RuntimeError",
                    "error": "boom",
                },
            ],
        },
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local", "wire_api": "responses"},
        created_at=None,
    )

    result = serialize_generated_script_run(row)

    assert result["pipeline_lineage_summary"] == {
        "profile": "openlineage-beam-inspired-generated-run-lineage-v1",
        "source": "generated_script_runs.profile_generation_evaluation_registration_lineage_json",
        "run": {
            "run_id": "generated-script-run:82",
            "status": "generated",
            "pipeline_stage": "evaluate",
            "acceptance_status": "needs_review",
        },
        "job": {
            "namespace": "webarchiver.generated_scripts",
            "name": "generated_script:12",
            "provider": "claude",
            "model": "gpt-5.5",
            "wire_api": "responses",
        },
        "stage_graph": {
            "model": "beam_pcollection_ptransform_lineage",
            "transforms": ["profile", "generate", "evaluate", "register"],
        },
        "input_datasets": [
            {
                "namespace": "webarchiver.generated_scripts",
                "name": "samples_json",
                "item_count": 2,
                "contains_raw_urls": True,
                "raw_values_in_summary": False,
            },
            {
                "namespace": "webarchiver.generated_scripts",
                "name": "benchmark_dataset:44",
                "item_count": 2,
                "contains_raw_urls": True,
                "raw_values_in_summary": False,
            },
        ],
        "output_datasets": [
            {
                "namespace": "webarchiver.generated_scripts",
                "name": "generated_script_runs.evaluation_json.trial_results",
                "item_count": 2,
                "successful_item_count": 1,
                "failed_item_count": 1,
            },
            {
                "namespace": "webarchiver.captures",
                "name": "get",
                "item_count": 1,
            },
        ],
        "limitations": [
            "compact_lineage_summary_only",
            "not_openlineage_event_emission",
            "not_runner_execution_graph",
            "not_raw_urls",
            "not_raw_field_values",
        ],
    }


def test_serialize_generated_script_run_returns_public_payload() -> None:
    created_at = datetime(2026, 5, 11, 12, 30, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[{"url": "https://example.com/article/1"}],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={"stage": "evaluate"},
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=created_at,
    )

    benchmark = SimpleNamespace(
        id=88,
        run_id=77,
        trial_index=0,
        url="https://example.com/article/1",
        success=True,
        capture_kind="get",
        capture_id=101,
        error_kind=None,
        error=None,
        result_json={"url": "https://example.com/article/1", "success": True},
        created_at=created_at,
    )
    prompt = SimpleNamespace(
        id=99,
        run_id=77,
        stage="profile",
        prompt_key="webarchiver.site_profile",
        prompt_version="2026-05-11.1",
        schema_name="webarchiver_site_profile",
        instructions="profile prompt",
        response_schema_json={"type": "object"},
        created_at=created_at,
    )

    assert serialize_generated_script_run(row, benchmarks=[benchmark], prompts=[prompt]) == {
        "id": 77,
        "script_id": 12,
        "provider": "claude",
        "pipeline_stage": "evaluate",
        "status": "generated",
        "model": "gpt-5.5",
        "provider_id": "codex_local",
        "provider_name": "codex-local",
        "base_url": "https://codex-compatible.example/v1",
        "wire_api": "responses",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "samples": [{"url": "https://example.com/article/1"}],
        "profile": {"stage": "profile"},
        "generation": {"stage": "generate"},
        "evaluation": {"stage": "evaluate"},
        "registration": {"script_id": 12, "status": "trial"},
        "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
        "benchmarks": [
            {
                "id": 88,
                "run_id": 77,
                "trial_index": 0,
                "url": "https://example.com/article/1",
                "success": True,
                "capture_kind": "get",
                "capture_id": 101,
                "error_kind": None,
                "error": None,
                "result": {"url": "https://example.com/article/1", "success": True},
                "created_at": "2026-05-11T12:30:00+00:00",
            }
        ],
        "prompts": [
            {
                "id": 99,
                "run_id": 77,
                "stage": "profile",
                "prompt_key": "webarchiver.site_profile",
                "prompt_version": "2026-05-11.1",
                "schema_name": "webarchiver_site_profile",
                "instructions": "profile prompt",
                "response_schema": {"type": "object"},
                "created_at": "2026-05-11T12:30:00+00:00",
            }
        ],
        "created_at": "2026-05-11T12:30:00+00:00",
    }


def test_generated_script_run_service_returns_serialized_row() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[],
        profile_json={
            "prompt": {
                "key": "webarchiver.site_profile",
                "version": "2026-05-11.1",
                "stage": "profile",
                "schema_name": "webarchiver_site_profile",
                "instructions": "profile prompt",
                "response_schema": {},
            }
        },
        generation_json={},
        evaluation_json={
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {"capture_kind": "get", "capture_id": 101},
                }
            ]
        },
        registration_json={},
        lineage_json={},
        created_at=None,
    )
    run_query = SimpleNamespace(filter=lambda *_args: SimpleNamespace(one_or_none=lambda: row))

    def query(model):
        if model.__name__ == "GeneratedScriptRun":
            return run_query
        raise AssertionError(f"unexpected removed ledger query: {model.__name__}")

    db = SimpleNamespace(query=query)

    service = GeneratedScriptRunService()

    result = service.get_generated_script_run(db, 77)

    assert result["id"] == 77
    assert result["benchmarks"][0]["id"] is None
    assert result["benchmarks"][0]["capture_id"] == 101
    assert result["prompts"][0]["id"] is None
    assert result["prompts"][0]["prompt_key"] == "webarchiver.site_profile"


def test_generated_script_run_service_lists_recent_runs_as_audit_summaries() -> None:
    created_at = datetime(2026, 5, 11, 14, 15, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            id=88,
            script_id=16,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="aixj_vip1",
            provider_name="aixj_vip",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="mixed_trial_results",
            generation_json={
                "script_name": "generated_example",
                "script_path": "scripts/generated/generated_example.py",
                "generation_plan": {
                    "extraction_schema": {
                        "record_type": "article",
                        "fields": [
                            {"name": "title", "field_type": "string", "required": True},
                            {"name": "author", "field_type": "string", "required": False},
                        ],
                        "key_fields": ["title"],
                    },
                    "template_hints": {
                        "generated_spec_save_policy": {
                            "useful_information": ["article body", "published date"],
                            "template_noise": ["global nav"],
                            "evidence_requirements": ["raw capture id"],
                            "raw_capture_policy": "required",
                        }
                    },
                },
            },
            evaluation_json={
                "stage": "evaluate",
                "benchmark_score": {
                    "total": 2,
                    "passed": 1,
                    "failed": 1,
                    "pass_rate": 0.5,
                    "status": "needs_review",
                    "reason": "benchmark_expectations_failed",
                },
            },
            created_at=created_at,
            samples_json=[
                {
                    "url": "https://example.com/thread/1",
                    "site_structure": {
                        "schema_version": "2026-05-12.1",
                        "source": "html",
                        "dom": {"max_depth": 4, "link_count": 2, "image_count": 0, "form_count": 0},
                        "repeated_blocks": [{"selector_hint": ".post", "count": 2}],
                        "pagination": {"has_next_link": True},
                        "auth_wall": {"risk_flags": []},
                        "content_hints": {"has_article": True, "has_time": False},
                    },
                }
            ],
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.list_generated_script_runs(db, limit=5)

    assert result == {
        "runs_limit": 5,
        "runs_count": 1,
        "runs_truncated": False,
        "runs": [
            {
                "id": 88,
                "script_id": 16,
                "provider": "claude",
                "pipeline_stage": "evaluate",
                "status": "generated",
                "model": "gpt-5.5",
                "provider_id": "aixj_vip1",
                "provider_name": "aixj_vip",
                "wire_api": "responses",
                "acceptance": {"status": "needs_review", "reason": "mixed_trial_results"},
                "script_name": "generated_example",
                "script_path": "scripts/generated/generated_example.py",
                "extraction_schema_summary": {
                    "record_type": "article",
                    "field_count": 2,
                    "key_fields": ["title"],
                    "required_fields": ["title"],
                },
                "save_policy_summary": {
                    "useful_information_count": 2,
                    "template_noise_count": 1,
                    "evidence_requirement_count": 1,
                    "raw_capture_policy": "required",
                },
                "site_structure_summary": {
                    "sample_count": 1,
                    "sources": ["html"],
                    "schema_versions": ["2026-05-12.1"],
                    "dom": {
                        "max_depth": 4,
                        "link_count": 2,
                        "image_count": 0,
                        "form_count": 0,
                    },
                    "repeated_block_count": 1,
                    "has_pagination": True,
                    "has_auth_wall": False,
                    "content_hints": {"has_article": True, "has_time": False},
                },
                "benchmark_score_summary": {
                    "total": 2,
                    "passed": 1,
                    "failed": 1,
                    "pass_rate": 0.5,
                    "status": "needs_review",
                    "reason": "benchmark_expectations_failed",
                },
                "functional_correctness_summary": {
                    "benchmark_task_count": 2,
                    "passed_task_count": 1,
                    "failed_task_count": 1,
                    "task_pass_rate": 0.5,
                    "status": "needs_review",
                    "reason": "benchmark_expectations_failed",
                },
                "created_at": "2026-05-11T14:15:00+00:00",
            }
        ]
    }


def test_generated_spec_manifest_summary_hash_is_stable_for_reordered_comparable_spec() -> None:
    service = GeneratedScriptRunService()
    first = _run_with_generation(
        {
            "generated_spec": {"spec_version": "generated-spec-v1"},
            "generated_spec_review_summary": {"spec_version": "generated-spec-v1", "record_type": "article"},
            "generated_spec_comparable": {
                "spec_version": "generated-spec-v1",
                "route_spec": {"routes": [{"name": "article"}]},
                "extraction_spec": {"record_type": "article", "key_fields": ["url"]},
            },
        }
    )
    second = _run_with_generation(
        {
            "generated_spec_comparable": {
                "extraction_spec": {"key_fields": ["url"], "record_type": "article"},
                "route_spec": {"routes": [{"name": "article"}]},
                "spec_version": "generated-spec-v1",
            },
            "generated_spec_review_summary": {"record_type": "article", "spec_version": "generated-spec-v1"},
            "generated_spec": {"spec_version": "generated-spec-v1"},
        }
    )
    db = SimpleNamespace(
        query=lambda _model: SimpleNamespace(
            order_by=lambda *_args: SimpleNamespace(limit=lambda _limit: SimpleNamespace(all=lambda: [first, second]))
        )
    )

    result = service.list_generated_script_runs(db, limit=5)

    hashes = [row["generated_spec_manifest_summary"]["manifest_hash"] for row in result["runs"]]
    assert hashes[0] == hashes[1]


def test_generated_spec_manifest_summary_is_absent_for_legacy_generation() -> None:
    result = serialize_generated_script_run_summary(
        _run_with_generation({"script_name": "legacy_generated", "script_path": "scripts/generated/legacy.py"})
    )

    assert "generated_spec_manifest_summary" not in result


def test_list_generated_script_runs_reports_runs_limit_count_and_truncation() -> None:
    service = GeneratedScriptRunService()
    rows = [
        _run_with_generation({"script_name": f"generated_{run_id}", "script_path": f"scripts/generated/{run_id}.py"})
        for run_id in (1, 2, 3)
    ]
    for run_id, row in zip((1, 2, 3), rows):
        row.id = run_id
    captured_limits: list[int] = []

    def limit_rows(limit: int):
        captured_limits.append(limit)
        return SimpleNamespace(all=lambda: rows[:limit])

    db = SimpleNamespace(
        query=lambda _model: SimpleNamespace(
            order_by=lambda *_args: SimpleNamespace(limit=limit_rows)
        )
    )

    result = service.list_generated_script_runs(db, limit=2)

    assert captured_limits == [3]
    assert result["runs_limit"] == 2
    assert result["runs_count"] == 2
    assert result["runs_truncated"] is True
    assert [row["id"] for row in result["runs"]] == [1, 2]


def _run_with_generation(generation_json: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(
        id=91,
        script_id=21,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="aixj_vip1",
        provider_name="aixj_vip",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="manual_review_required",
        generation_json=generation_json,
        evaluation_json={},
        created_at=None,
        samples_json=[],
    )


def _schema_validation_run_row() -> SimpleNamespace:
    """Build a minimal run row whose evaluation carries per-trial
    ``script_validation_report`` evidence so the new schema-validation summary
    helper can aggregate it."""

    return SimpleNamespace(
        id=901,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="schema_validation_failures",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate", "script_name": "example", "script_path": "/tmp/example.py"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/a/1",
                    "success": True,
                    "result": {"capture_kind": "get", "capture_id": 1},
                    "script_validation_report": {
                        "passed": False,
                        "errors": [],
                        "field_fill_rate": {"url": 1.0, "title": 1.0, "body": 0.0},
                        "average_fill_rate": 0.667,
                    },
                    "failed_schema_fields": ["body"],
                },
                {
                    "url": "https://example.com/a/2",
                    "success": True,
                    "result": {"capture_kind": "get", "capture_id": 2},
                    "script_validation_report": {
                        "passed": False,
                        "errors": [],
                        "field_fill_rate": {"url": 1.0, "title": 0.0, "body": 0.0},
                        "average_fill_rate": 0.333,
                    },
                    "failed_schema_fields": ["title", "body"],
                },
            ],
        },
        registration_json={},
        lineage_json={},
        created_at=None,
        sample_summaries_json=None,
    )


def test_serialize_generated_script_run_includes_schema_validation_field_summary() -> None:
    row = _schema_validation_run_row()
    result = serialize_generated_script_run(row)
    summary = result.get("schema_validation_field_summary")
    assert summary is not None
    assert summary["profile"] == "great-expectations-inspired-generated-schema-validation-field-summary-v1"
    assert summary["validated_trial_count"] == 2
    assert summary["trials_with_failed_fields"] == 2
    assert summary["mean_average_fill_rate"] == pytest.approx(0.5, abs=0.01)
    per_field = {entry["field"]: entry for entry in summary["per_field"]}
    assert per_field["url"]["mean_fill_rate"] == 1.0
    assert per_field["title"]["mean_fill_rate"] == 0.5
    assert per_field["body"]["mean_fill_rate"] == 0.0
    assert per_field["title"]["failure_count"] == 1
    assert per_field["body"]["failure_count"] == 2
    assert summary["failed_field_count"] == 2


def test_serialize_generated_script_run_summary_includes_schema_validation_field_summary() -> None:
    row = _schema_validation_run_row()
    summary_payload = serialize_generated_script_run_summary(row)
    assert "schema_validation_field_summary" in summary_payload
    assert summary_payload["schema_validation_field_summary"]["validated_trial_count"] == 2


def test_serialize_generated_script_run_omits_schema_validation_summary_when_no_validation_evidence() -> None:
    row = SimpleNamespace(
        id=902,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[],
        profile_json={},
        generation_json={"script_name": "x", "script_path": "/tmp/x.py"},
        evaluation_json={"trial_results": [{"url": "https://example.com/x", "success": True, "result": {}}]},
        registration_json={},
        lineage_json={},
        created_at=None,
        sample_summaries_json=None,
    )
    result = serialize_generated_script_run(row)
    assert "schema_validation_field_summary" not in result
