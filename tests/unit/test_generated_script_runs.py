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
    GeneratedAiBudgetApproval,
    GeneratedAiProviderBillingReconciliation,
    GeneratedAiCallQuotaLedger,
    GeneratedAiProviderPriceVersion,
    GeneratedCrawlerAutomationRequest,
    GeneratedLearningSampleLabel,
    GeneratedLearningSnapshotExportResult,
    GeneratedLearningSnapshotExportWorkItem,
    GeneratedLearningSnapshotManifest,
    GeneratedPromptModelOfflineReplayResult,
    GeneratedPromptModelOfflineReplayWorkItem,
    GeneratedPromptModelRolloutDecision,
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


class _FakeSnapshotExportStorage:
    def __init__(self) -> None:
        self.writes: dict[str, bytes] = {}

    def put_bytes(self, key: str, data: bytes, content_type: str | None = None) -> SimpleNamespace:
        self.writes[key] = data
        return SimpleNamespace(
            storage_key=f"fake-storage://{key}",
            content_hash=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            content_type=content_type,
        )

    def get_bytes(self, key: str) -> bytes:
        normalized_key = key.removeprefix("fake-storage://")
        return self.writes[normalized_key]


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

    benchmark_rows = db.added[1:3]
    assert len(benchmark_rows) == 2
    assert benchmark_rows[0].run_id == 77
    assert benchmark_rows[0].trial_index == 0
    assert benchmark_rows[0].url == "https://example.com/article/1"
    assert benchmark_rows[0].success is True
    assert benchmark_rows[0].capture_id == 101
    assert benchmark_rows[0].capture_kind == "get"
    assert benchmark_rows[1].trial_index == 1
    assert benchmark_rows[1].url == "https://example.com/article/2"
    assert benchmark_rows[1].success is False
    assert benchmark_rows[1].error_kind == "RuntimeError"
    assert benchmark_rows[1].error == "boom"

    prompt_rows = db.added[3:]
    assert len(prompt_rows) == 2
    assert prompt_rows[0].run_id == 77
    assert prompt_rows[0].stage == "profile"
    assert prompt_rows[0].prompt_key == "webarchiver.site_profile"
    assert prompt_rows[0].prompt_version == "2026-05-11.1"
    assert prompt_rows[0].schema_name == "webarchiver_site_profile"
    assert prompt_rows[0].instructions == "profile prompt"
    assert prompt_rows[0].response_schema_json == {"type": "object"}
    assert prompt_rows[1].stage == "generate"
    assert prompt_rows[1].prompt_key == "webarchiver.script_generation_plan"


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

    benchmark_rows = db.added[1:2]
    assert len(benchmark_rows) == 1
    assert benchmark_rows[0].error_kind == "runtime_error"
    assert benchmark_rows[0].result_json["error_kind"] == raw_error_kind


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
    prompt_rows = db.added[1:]
    assert len(prompt_rows) == 1
    assert prompt_rows[0].stage == "summarize_page"
    assert prompt_rows[0].prompt_key == "webarchiver.page_summary"
    assert prompt_rows[0].schema_name == "webarchiver_page_summary"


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


def test_generated_script_run_service_profiles_validation_outcomes_across_recent_runs() -> None:
    rows = [
        SimpleNamespace(
            id=91,
            script_id=12,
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
                                {"field": "title", "passed": True, "confidence_passed": True, "provenance_passed": True}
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
                                    "actual_provenance": {"raw": "must-not-copy"},
                                    "confidence_passed": False,
                                    "provenance_passed": False,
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
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=92,
            script_id=12,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "acceptance": {"status": "accepted", "reason": "benchmark_expectations_passed"},
                "trial_results": [
                    {
                        "url": "https://example.com/article/3",
                        "success": True,
                        "benchmark_expectation": {
                            "schema_field_expectations": [{"field": "title", "passed": True}],
                            "quality_expectations": [
                                {"metric": "require_probably_readable", "expected": True, "actual": True, "passed": True},
                                {"metric": "max_template_noise_ratio", "expected": 0.25, "actual": 0.12, "passed": True},
                            ],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=93,
            script_id=12,
            provider="claude",
            pipeline_stage="profile",
            status="profiled",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status=None,
            acceptance_reason=None,
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.validation_outcome_scorecard(db, limit=25)

    assert result == {
        "profile": "whylogs-inspired-generated-validation-profile-v1",
        "source": "generated_script_runs.validation_outcome_summary",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "unprofiled_run_count": 1,
        "trial_count": 3,
        "validated_trial_count": 3,
        "expectation_count": 7,
        "passed_expectation_count": 5,
        "failed_expectation_count": 2,
        "pass_rate": 0.71,
        "quality_gate_status_counts": {"needs_repair": 1, "passed": 1},
        "acceptance_status_counts": {"accepted": 1, "needs_review": 1},
        "failed_quality_metric_profile_limit": 10,
        "failed_quality_metric_profile_count": 1,
        "failed_quality_metric_profile_total_count": 1,
        "failed_quality_metric_profile_truncated": False,
        "failed_quality_metric_profiles": [{"metric": "max_template_noise_ratio", "run_count": 1}],
        "failed_schema_field_profile_limit": 10,
        "failed_schema_field_profile_count": 1,
        "failed_schema_field_profile_total_count": 1,
        "failed_schema_field_profile_truncated": False,
        "failed_schema_field_profiles": [{"field": "author", "run_count": 1}],
        "repair_target_profile_limit": 10,
        "repair_target_profile_count": 1,
        "repair_target_profile_total_count": 1,
        "repair_target_profile_truncated": False,
        "repair_target_profiles": [
            {
                "target": "readable_text_extraction.readability_signal.template_noise_ratio",
                "run_count": 1,
            }
        ],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_validation_store",
            "not_prompt_retry",
            "not_auto_script_promotion",
            "not_drift_detector",
        ],
    }
    assert "must-not-copy" not in json.dumps(result)


def test_validation_outcome_scorecard_bounds_failed_quality_metric_profiles() -> None:
    row = SimpleNamespace(
        id=91,
        script_id=12,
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
        created_at=None,
    )
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: [row])))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.validation_outcome_scorecard(db, limit=25)

    assert result["failed_quality_metric_profile_limit"] == 10
    assert result["failed_quality_metric_profile_count"] == 10
    assert result["failed_quality_metric_profile_total_count"] == 12
    assert result["failed_quality_metric_profile_truncated"] is True
    assert result["failed_quality_metric_profiles"] == [
        {"metric": f"metric_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_validation_outcome_scorecard_bounds_failed_schema_field_profiles() -> None:
    row = SimpleNamespace(
        id=91,
        script_id=12,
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
        created_at=None,
    )
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: [row])))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.validation_outcome_scorecard(db, limit=25)

    assert result["failed_schema_field_profile_limit"] == 10
    assert result["failed_schema_field_profile_count"] == 10
    assert result["failed_schema_field_profile_total_count"] == 12
    assert result["failed_schema_field_profile_truncated"] is True
    assert result["failed_schema_field_profiles"] == [
        {"field": f"field_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_validation_outcome_scorecard_bounds_repair_target_profiles(monkeypatch: pytest.MonkeyPatch) -> None:
    def repair_hint(metric: str) -> dict[str, str]:
        return {"target": f"target.{metric}", "instruction": "repair generated validation target"}

    monkeypatch.setattr(generated_runs_module, "_benchmark_quality_repair_hint_for_metric", repair_hint)
    row = SimpleNamespace(
        id=94,
        script_id=12,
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
        created_at=None,
    )
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: [row])))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.validation_outcome_scorecard(db, limit=25)

    assert result["repair_target_profile_limit"] == 10
    assert result["repair_target_profile_count"] == 10
    assert result["repair_target_profile_total_count"] == 12
    assert result["repair_target_profile_truncated"] is True
    assert result["repair_target_profiles"] == [
        {"target": f"target.metric_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_repair_readiness_scorecard_aggregates_recent_validation_failures_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=111,
            script_id=12,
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
            profile_json={"stage": "profile"},
            generation_json={
                "stage": "generate",
                "generated_spec_repair_summary": {
                    "profile": "guardrails-instructor-inspired-generated-spec-repair-summary-v1",
                    "source": "generated_spec_validation",
                    "repair_attempt_count": 1,
                    "repair_attempts_used": 1,
                    "status_counts": {"invalid": 1},
                    "raw_errors": [{"message": "must-not-copy"}],
                },
            },
            evaluation_json={
                "stage": "evaluate",
                "evaluation_repair_summary": {
                    "profile": "guardrails-instructor-inspired-evaluation-repair-summary-v1",
                    "source": "evaluation_feedback",
                    "repair_attempt_count": 2,
                    "repair_cycle_count": 2,
                    "acceptance_status_counts": {"needs_review": 1, "accepted": 1},
                    "previous_feedback": {"summary": "must-not-copy", "url": "https://example.com/private/article"},
                },
                "trial_results": [
                    {
                        "url": "https://example.com/private/article",
                        "success": True,
                        "raw_validation_payload": "must-not-copy",
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {
                                    "metric": "max_template_noise_ratio",
                                    "expected": 0.25,
                                    "actual": 0.74,
                                    "passed": False,
                                }
                            ],
                            "schema_field_expectations": [
                                {
                                    "field": "author",
                                    "passed": False,
                                    "actual": "must-not-copy",
                                    "confidence_passed": False,
                                    "provenance_passed": False,
                                }
                            ],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=112,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={
                "stage": "generate",
                "generated_spec_repair_summary": {
                    "profile": "guardrails-instructor-inspired-generated-spec-repair-summary-v1",
                    "source": "generated_spec_validation",
                    "repair_attempt_count": 1,
                    "repair_attempts_used": 1,
                    "status_counts": {"invalid": 1},
                },
            },
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://example.com/ok",
                        "success": True,
                        "result": {
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.12,
                                "useful_text_signature": {"digest": "digest-ok-a"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {
                                    "metric": "max_template_noise_ratio",
                                    "expected": 0.25,
                                    "actual": 0.12,
                                    "passed": True,
                                }
                            ],
                            "schema_field_expectations": [{"field": "title", "passed": True}],
                        },
                    },
                    {
                        "url": "https://example.com/ok-duplicate",
                        "success": True,
                        "result": {
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.12,
                                "useful_text_signature": {"digest": "digest-ok-b"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {
                                    "metric": "max_template_noise_ratio",
                                    "expected": 0.25,
                                    "actual": 0.12,
                                    "passed": True,
                                }
                            ],
                            "schema_field_expectations": [{"field": "title", "passed": True}],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=113,
            script_id=12,
            provider="claude",
            pipeline_stage="profile",
            status="profiled",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status=None,
            acceptance_reason=None,
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.repair_readiness_scorecard(db, limit=25)

    assert result == {
        "profile": "guardrails-instructor-inspired-generated-repair-readiness-profile-v1",
        "source": "generated_script_runs.validation_runtime_and_repair_attempt_summaries",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "unprofiled_run_count": 1,
        "needs_repair_run_count": 2,
        "passed_run_count": 0,
        "reask_candidate_count": 2,
        "repair_target_count": 1,
        "save_policy_repair_directive_count": 1,
        "storage_policy_repair_directive_count": 1,
        "near_duplicate_storage_skip_candidate_count": 1,
        "near_duplicate_storage_skip_cluster_count": 1,
        "failed_quality_metric_count": 1,
        "failed_schema_field_count": 1,
        "runtime_failure_count": 0,
        "confidence_failure_count": 1,
        "provenance_failure_count": 1,
        "repair_attempted_run_count": 2,
        "generated_spec_repair_attempt_count": 2,
        "evaluation_repair_attempt_count": 2,
        "evaluation_repair_cycle_count": 2,
        "total_repair_attempt_count": 4,
        "repair_attempt_source_counts": {
            "evaluation_feedback": 2,
            "generated_spec_validation": 2,
        },
        "failed_quality_metric_profile_limit": 10,
        "failed_quality_metric_profile_count": 1,
        "failed_quality_metric_profile_total_count": 1,
        "failed_quality_metric_profile_truncated": False,
        "failed_quality_metric_profiles": [{"metric": "max_template_noise_ratio", "run_count": 1}],
        "failed_schema_field_profile_limit": 10,
        "failed_schema_field_profile_count": 1,
        "failed_schema_field_profile_total_count": 1,
        "failed_schema_field_profile_truncated": False,
        "failed_schema_field_profiles": [{"field": "author", "run_count": 1}],
        "runtime_failure_profile_limit": 10,
        "runtime_failure_profile_count": 0,
        "runtime_failure_profile_total_count": 0,
        "runtime_failure_profile_truncated": False,
        "runtime_failure_profiles": [],
        "repair_target_profile_limit": 10,
        "repair_target_profile_count": 1,
        "repair_target_profile_total_count": 1,
        "repair_target_profile_truncated": False,
        "repair_target_profiles": [
            {
                "target": "readable_text_extraction.readability_signal.template_noise_ratio",
                "run_count": 1,
            }
        ],
        "save_policy_repair_directive_profile_limit": 10,
        "save_policy_repair_directive_profile_count": 1,
        "save_policy_repair_directive_profile_total_count": 1,
        "save_policy_repair_directive_profile_truncated": False,
        "save_policy_repair_directive_profiles": [{"directive": "reduce_template_noise", "run_count": 1}],
        "storage_policy_repair_directive_profile_limit": 10,
        "storage_policy_repair_directive_profile_count": 1,
        "storage_policy_repair_directive_profile_total_count": 1,
        "storage_policy_repair_directive_profile_truncated": False,
        "storage_policy_repair_directive_profiles": [
            {
                "directive": "near_duplicate_storage_skip_pressure",
                "run_count": 1,
                "candidate_count": 1,
                "cluster_count": 1,
            }
        ],
        "repair_attempt_source_profile_limit": 10,
        "repair_attempt_source_profile_count": 2,
        "repair_attempt_source_profile_total_count": 2,
        "repair_attempt_source_profile_truncated": False,
        "repair_attempt_source_profiles": [
            {"source": "evaluation_feedback", "run_count": 1, "attempt_count": 2},
            {"source": "generated_spec_validation", "run_count": 2, "attempt_count": 2},
        ],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_validation_store",
            "not_prompt_retry",
            "not_auto_runtime_repair_execution",
            "not_auto_script_promotion",
            "not_raw_repair_attempt_store",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "raw_text_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped


def test_repair_readiness_scorecard_bounds_failed_quality_metric_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=800,
            script_id=12,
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
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.repair_readiness_scorecard(db, limit=25)

    assert result["failed_quality_metric_profile_limit"] == 10
    assert result["failed_quality_metric_profile_count"] == 10
    assert result["failed_quality_metric_profile_total_count"] == 12
    assert result["failed_quality_metric_profile_truncated"] is True
    assert result["failed_quality_metric_profiles"] == [
        {"metric": f"metric_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_repair_readiness_scorecard_bounds_failed_schema_field_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=801,
            script_id=12,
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
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.repair_readiness_scorecard(db, limit=25)

    assert result["failed_schema_field_profile_limit"] == 10
    assert result["failed_schema_field_profile_count"] == 10
    assert result["failed_schema_field_profile_total_count"] == 12
    assert result["failed_schema_field_profile_truncated"] is True
    assert result["failed_schema_field_profiles"] == [
        {"field": f"field_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_repair_readiness_scorecard_bounds_runtime_failure_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=820 + index,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="trial_failed",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": f"https://example.com/article/{index}",
                        "success": False,
                        "error_kind": f"RuntimeKind{index:02d}",
                    }
                ],
            },
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.repair_readiness_scorecard(db, limit=25)

    assert result["runtime_failure_profile_limit"] == 10
    assert result["runtime_failure_profile_count"] == 10
    assert result["runtime_failure_profile_total_count"] == 12
    assert result["runtime_failure_profile_truncated"] is True
    assert result["runtime_failure_profiles"] == [
        {"error_kind": f"RuntimeKind{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_repair_readiness_scorecard_bounds_save_policy_repair_directive_profiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def repair_directives(_metrics: object) -> list[str]:
        return [f"directive_{index:02d}" for index in range(12)]

    monkeypatch.setattr(
        generated_runs_module,
        "_save_policy_repair_directives_from_quality_metrics",
        repair_directives,
    )
    rows = [
        SimpleNamespace(
            id=832,
            script_id=12,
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
                                    "metric": "max_template_noise_ratio",
                                    "expected": True,
                                    "actual": False,
                                    "passed": False,
                                }
                            ],
                        },
                    }
                ],
            },
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.repair_readiness_scorecard(db, limit=25)

    assert result["save_policy_repair_directive_profile_limit"] == 10
    assert result["save_policy_repair_directive_profile_count"] == 10
    assert result["save_policy_repair_directive_profile_total_count"] == 12
    assert result["save_policy_repair_directive_profile_truncated"] is True
    assert result["save_policy_repair_directive_profiles"] == [
        {"directive": f"directive_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_repair_readiness_scorecard_bounds_storage_policy_repair_directive_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=833,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="near_duplicate_storage_skip_pressure",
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
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                        },
                    },
                    {
                        "url": "https://example.com/article/2",
                        "success": True,
                        "result": {
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                            },
                        },
                    },
                ],
            },
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.repair_readiness_scorecard(db, limit=25)

    assert result["storage_policy_repair_directive_profile_limit"] == 10
    assert result["storage_policy_repair_directive_profile_count"] == 1
    assert result["storage_policy_repair_directive_profile_total_count"] == 1
    assert result["storage_policy_repair_directive_profile_truncated"] is False
    assert result["storage_policy_repair_directive_profiles"] == [
        {
            "directive": "near_duplicate_storage_skip_pressure",
            "run_count": 1,
            "candidate_count": 1,
            "cluster_count": 1,
        }
    ]


def test_repair_readiness_scorecard_bounds_repair_attempt_source_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=840 + index,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="repair_attempted",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "evaluation_repair_summary": {
                    "profile": "guardrails-instructor-inspired-evaluation-repair-summary-v1",
                    "source": f"repair_source_{index:02d}",
                    "repair_attempt_count": 1,
                    "repair_cycle_count": 1,
                },
            },
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.repair_readiness_scorecard(db, limit=25)

    assert result["repair_attempt_source_profile_limit"] == 10
    assert result["repair_attempt_source_profile_count"] == 10
    assert result["repair_attempt_source_profile_total_count"] == 12
    assert result["repair_attempt_source_profile_truncated"] is True
    assert result["repair_attempt_source_profiles"] == [
        {"source": f"repair_source_{index:02d}", "run_count": 1, "attempt_count": 1}
        for index in range(10)
    ]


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


def test_browser_escalation_scorecard_aggregates_recent_advisories_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=421,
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
            profile_json={"stage": "profile"},
            generation_json={"script_name": "generated_a", "script_path": "/tmp/a.py"},
            evaluation_json={
                "browser_escalation_summary": {
                    "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
                    "source": "generated_workflow.browser_escalation_recommendation",
                    "current_runtime_mode": "requests_only",
                    "recommended_runtime_mode": "selective_render",
                    "trigger": "schema_validation_failures",
                    "reason_count": 1,
                    "reasons": ["rendered content is required for extraction"],
                    "raw_url": "https://example.com/private",
                    "raw_validation_payload": "must-not-copy",
                    "limitations": [],
                }
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=422,
            script_id=18,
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
            profile_json={"stage": "profile"},
            generation_json={"script_name": "generated_b", "script_path": "/tmp/b.py"},
            evaluation_json={
                "browser_escalation_summary": {
                    "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
                    "source": "generated_workflow.browser_escalation_recommendation",
                    "current_runtime_mode": "requests_only",
                    "recommended_runtime_mode": "selective_render",
                    "trigger": "benchmark_expectations_failed",
                    "reason_count": 1,
                    "reasons": ["rendered content is required for extraction"],
                    "limitations": [],
                }
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=423,
            script_id=19,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"script_name": "generated_c", "script_path": "/tmp/c.py"},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.browser_escalation_scorecard(db, limit=25)

    assert result == {
        "profile": "stagehand-browser-use-inspired-browser-escalation-profile-v1",
        "source": "generated_script_runs.browser_escalation_summary",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "unprofiled_run_count": 1,
        "escalation_advisory_run_count": 2,
        "current_runtime_mode_counts": {"requests_only": 2},
        "recommended_runtime_mode_counts": {"selective_render": 2},
        "trigger_counts": {
            "benchmark_expectations_failed": 1,
            "schema_validation_failures": 1,
        },
        "reason_counts": {"rendered content is required for extraction": 2},
        "recommended_runtime_mode_profiles": [{"runtime_mode": "selective_render", "run_count": 2}],
        "trigger_profile_limit": 10,
        "trigger_profile_count": 2,
        "trigger_profile_total_count": 2,
        "trigger_profile_truncated": False,
        "trigger_profiles": [
            {"trigger": "benchmark_expectations_failed", "run_count": 1},
            {"trigger": "schema_validation_failures", "run_count": 1},
        ],
        "reason_profile_limit": 10,
        "reason_profile_count": 1,
        "reason_profile_total_count": 1,
        "reason_profile_truncated": False,
        "reason_profiles": [{"reason": "rendered content is required for extraction", "run_count": 2}],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "advisory_only",
            "not_automatic_trial_rerun",
            "not_runtime_browser_capability_grant",
            "not_raw_validation_store",
            "raw_urls_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped


def test_browser_escalation_scorecard_bounds_trigger_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=500 + index,
            script_id=18,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="manual_review_required",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"script_name": "generated", "script_path": "/tmp/generated.py"},
            evaluation_json={
                "browser_escalation_summary": {
                    "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
                    "source": "generated_workflow.browser_escalation_recommendation",
                    "current_runtime_mode": "requests_only",
                    "recommended_runtime_mode": "selective_render",
                    "trigger": f"trigger_{index:02d}",
                    "reason_count": 1,
                    "reasons": ["rendered content is required for extraction"],
                    "limitations": [],
                }
            },
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.browser_escalation_scorecard(db, limit=25)

    assert result["trigger_profile_limit"] == 10
    assert result["trigger_profile_count"] == 10
    assert result["trigger_profile_total_count"] == 12
    assert result["trigger_profile_truncated"] is True
    assert result["trigger_profiles"] == [
        {"trigger": f"trigger_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_browser_escalation_scorecard_bounds_reason_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=520 + index,
            script_id=18,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="manual_review_required",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"script_name": "generated", "script_path": "/tmp/generated.py"},
            evaluation_json={
                "browser_escalation_summary": {
                    "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
                    "source": "generated_workflow.browser_escalation_recommendation",
                    "current_runtime_mode": "requests_only",
                    "recommended_runtime_mode": "selective_render",
                    "trigger": "schema_validation_failures",
                    "reason_count": 1,
                    "reasons": [f"reason_{index:02d}"],
                    "limitations": [],
                }
            },
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.browser_escalation_scorecard(db, limit=25)

    assert result["reason_profile_limit"] == 10
    assert result["reason_profile_count"] == 10
    assert result["reason_profile_total_count"] == 12
    assert result["reason_profile_truncated"] is True
    assert result["reason_profiles"] == [
        {"reason": f"reason_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_ai_call_usage_scorecard_aggregates_provider_usage_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=501,
            script_id=31,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[{"url": "https://example.com/private", "html": "<html>must-not-copy</html>"}],
            sample_summaries_json=[
                {
                    "summary": "sample summary",
                    "ai_call": {
                        "profile": "openai-responses-ai-call-usage-v1",
                        "model": "gpt-5.5",
                        "prompt_key": "webarchiver.page_summary",
                        "prompt_version": "2026-05-12.1",
                        "prompt_schema_name": "webarchiver_page_summary",
                        "attempt_count": 1,
                        "duration_ms": 120,
                        "usage": {"input_tokens": 30, "output_tokens": 10, "total_tokens": 40},
                        "response_cache": {
                            "profile": "webarchiver-ai-provider-response-cache-event-v1",
                            "cache_hit": True,
                            "cache_write": False,
                            "provider_call_skipped": True,
                        },
                    },
                }
            ],
            profile_json={
                "stage": "profile",
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.site_profile",
                    "prompt_version": "2026-05-12.1",
                    "prompt_schema_name": "webarchiver_site_profile",
                    "attempt_count": 2,
                    "duration_ms": 250,
                    "usage": {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140},
                    "raw_prompt": "must-not-copy",
                },
            },
            generation_json={
                "stage": "generate",
                "script_name": "generated_example",
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.script_generation_plan",
                    "prompt_version": "2026-05-12.3",
                    "prompt_schema_name": "webarchiver_script_generation_plan",
                    "attempt_count": 1,
                    "duration_ms": 400,
                    "usage": {"input_tokens": 200, "output_tokens": 70, "total_tokens": 270},
                    "response_cache": {
                        "profile": "webarchiver-ai-provider-response-cache-event-v1",
                        "cache_hit": False,
                        "cache_write": True,
                        "provider_call_skipped": False,
                    },
                },
            },
            evaluation_json={},
            created_at=None,
        ),
        SimpleNamespace(
            id=502,
            script_id=32,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model="gpt-5.4",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="schema_validation_failures",
            samples_json=[],
            sample_summaries_json=[],
            profile_json={"stage": "profile"},
            generation_json={
                "stage": "generate_spec",
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.4",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.1",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "attempt_count": 3,
                    "duration_ms": 900,
                    "usage": {"input_tokens": 300, "output_tokens": 120, "total_tokens": 420},
                },
            },
            evaluation_json={},
            created_at=None,
        ),
        SimpleNamespace(
            id=503,
            script_id=33,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            sample_summaries_json=[],
            profile_json={},
            generation_json={},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.ai_call_usage_scorecard(db, limit=25)

    assert result == {
        "profile": "openai-responses-generated-ai-call-usage-scorecard-v1",
        "source": "generated_script_runs.profile_generation_sample_summary_ai_call",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "unprofiled_run_count": 1,
        "ai_call_count": 4,
        "total_input_tokens": 630,
        "total_output_tokens": 240,
        "total_tokens": 870,
        "total_attempt_count": 7,
        "total_duration_ms": 1670,
        "average_total_tokens_per_profiled_run": 435.0,
        "token_budget_summary": {
            "profile": "openai-responses-generated-ai-call-token-budget-summary-v1",
            "budget_status": "not_configured",
            "token_budget": None,
            "total_tokens": 870,
            "remaining_tokens": None,
            "over_budget_tokens": 0,
            "budget_used_ratio": None,
            "budget_scope": "recent_input_run_window",
            "enforcement": "scorecard_only",
        },
        "price_estimate_summary": {
            "profile": "openai-responses-generated-ai-call-price-estimate-summary-v1",
            "estimate_status": "not_configured",
            "price_source": None,
            "price_scope": "recent_input_run_window",
            "authoritative_price_table": False,
            "input_token_price_usd_per_million": None,
            "output_token_price_usd_per_million": None,
            "total_input_tokens": 630,
            "total_output_tokens": 240,
            "estimated_input_cost_usd": None,
            "estimated_output_cost_usd": None,
            "estimated_total_cost_usd": None,
            "enforcement": "scorecard_only",
        },
        "response_cache_summary": {
            "profile": "openai-responses-generated-ai-call-response-cache-summary-v1",
            "source": "ai_call.response_cache",
            "scope": "recent_input_run_window",
            "ai_call_count": 4,
            "response_cache_observed_count": 2,
            "response_cache_missing_count": 2,
            "cache_hit_count": 1,
            "cache_write_count": 1,
            "provider_call_skipped_count": 1,
            "cache_hit_ratio": 0.5,
            "provider_skip_ratio": 0.25,
            "observation": "compact_metadata_only",
            "request_input_returned": False,
            "prompt_text_returned": False,
            "completion_text_returned": False,
        },
        "prompt_key_profile_limit": 10,
        "prompt_key_profile_count": 4,
        "prompt_key_profile_total_count": 4,
        "prompt_key_profile_truncated": False,
        "prompt_key_profiles": [
            {"prompt_key": "webarchiver.generated_spec_v1", "call_count": 1, "total_tokens": 420},
            {"prompt_key": "webarchiver.page_summary", "call_count": 1, "total_tokens": 40},
            {"prompt_key": "webarchiver.script_generation_plan", "call_count": 1, "total_tokens": 270},
            {"prompt_key": "webarchiver.site_profile", "call_count": 1, "total_tokens": 140},
        ],
        "stage_profile_limit": 10,
        "stage_profile_count": 3,
        "stage_profile_total_count": 3,
        "stage_profile_truncated": False,
        "stage_profiles": [
            {"stage": "generation", "call_count": 2, "total_tokens": 690},
            {"stage": "profile", "call_count": 1, "total_tokens": 140},
            {"stage": "sample_summary", "call_count": 1, "total_tokens": 40},
        ],
        "model_profile_limit": 10,
        "model_profile_count": 2,
        "model_profile_total_count": 2,
        "model_profile_truncated": False,
        "model_profiles": [
            {"model": "gpt-5.4", "call_count": 1, "total_tokens": 420},
            {"model": "gpt-5.5", "call_count": 3, "total_tokens": 450},
        ],
        "top_token_call_limit": 10,
        "top_token_call_count": 4,
        "top_token_call_truncated": False,
        "top_token_call_profiles": [
            {
                "run_id": 502,
                "stage": "generation",
                "prompt_key": "webarchiver.generated_spec_v1",
                "model": "gpt-5.4",
                "input_tokens": 300,
                "output_tokens": 120,
                "total_tokens": 420,
                "attempt_count": 3,
                "duration_ms": 900,
            },
            {
                "run_id": 501,
                "stage": "generation",
                "prompt_key": "webarchiver.script_generation_plan",
                "model": "gpt-5.5",
                "input_tokens": 200,
                "output_tokens": 70,
                "total_tokens": 270,
                "attempt_count": 1,
                "duration_ms": 400,
            },
            {
                "run_id": 501,
                "stage": "profile",
                "prompt_key": "webarchiver.site_profile",
                "model": "gpt-5.5",
                "input_tokens": 100,
                "output_tokens": 40,
                "total_tokens": 140,
                "attempt_count": 2,
                "duration_ms": 250,
            },
            {
                "run_id": 501,
                "stage": "sample_summary",
                "prompt_key": "webarchiver.page_summary",
                "model": "gpt-5.5",
                "input_tokens": 30,
                "output_tokens": 10,
                "total_tokens": 40,
                "attempt_count": 1,
                "duration_ms": 120,
            },
        ],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "token_usage_only",
            "recent_window_token_budget_scorecard",
            "response_cache_observation_only",
            "top_token_calls_bounded",
            "operator_supplied_price_estimate_only",
            "not_authoritative_price_estimate",
            "not_budget_enforcement",
            "single_process_response_cache_only",
            "not_persistent_prompt_cache",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
            "raw_urls_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped


def test_ai_call_usage_scorecard_reports_token_budget_status() -> None:
    rows = [
        SimpleNamespace(
            id=550,
            samples_json=[],
            sample_summaries_json=[],
            profile_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.site_profile",
                    "attempt_count": 1,
                    "duration_ms": 100,
                    "usage": {"input_tokens": 80, "output_tokens": 20, "total_tokens": 100},
                }
            },
            generation_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.script_generation_plan",
                    "attempt_count": 1,
                    "duration_ms": 200,
                    "usage": {"input_tokens": 90, "output_tokens": 60, "total_tokens": 150},
                }
            },
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    within = service.ai_call_usage_scorecard(db, limit=25, token_budget=300)
    over = service.ai_call_usage_scorecard(db, limit=25, token_budget=200)

    assert within["token_budget_summary"] == {
        "profile": "openai-responses-generated-ai-call-token-budget-summary-v1",
        "budget_status": "within_budget",
        "token_budget": 300,
        "total_tokens": 250,
        "remaining_tokens": 50,
        "over_budget_tokens": 0,
        "budget_used_ratio": 0.8333,
        "budget_scope": "recent_input_run_window",
        "enforcement": "scorecard_only",
    }
    assert over["token_budget_summary"] == {
        "profile": "openai-responses-generated-ai-call-token-budget-summary-v1",
        "budget_status": "over_budget",
        "token_budget": 200,
        "total_tokens": 250,
        "remaining_tokens": 0,
        "over_budget_tokens": 50,
        "budget_used_ratio": 1.25,
        "budget_scope": "recent_input_run_window",
        "enforcement": "scorecard_only",
    }


def test_prompt_model_evaluation_scorecard_profiles_versions_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=560,
            script_id=41,
            model="gpt-5.5",
            acceptance_status="accepted",
            acceptance_reason="benchmark_expectations_passed",
            samples_json=[{"url": "https://example.com/private", "html": "<html>must-not-copy</html>"}],
            sample_summaries_json=[
                {
                    "summary": "must-not-copy",
                    "ai_call": {
                        "profile": "openai-responses-ai-call-usage-v1",
                        "model": "gpt-5.5",
                        "prompt_key": "webarchiver.page_summary",
                        "prompt_version": "2026-05-12.1",
                        "prompt_schema_name": "webarchiver_page_summary",
                        "attempt_count": 1,
                        "duration_ms": 50,
                        "usage": {"input_tokens": 20, "output_tokens": 5, "total_tokens": 25},
                    },
                }
            ],
            profile_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.site_profile",
                    "prompt_version": "2026-05-12.1",
                    "prompt_schema_name": "webarchiver_site_profile",
                    "attempt_count": 1,
                    "duration_ms": 100,
                    "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
                    "raw_prompt": "must-not-copy",
                }
            },
            generation_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.2",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "attempt_count": 2,
                    "duration_ms": 300,
                    "usage": {"input_tokens": 300, "output_tokens": 80, "total_tokens": 380},
                    "response_cache": {
                        "profile": "webarchiver-ai-provider-response-cache-event-v1",
                        "cache_hit": False,
                        "cache_write": True,
                        "provider_call_skipped": False,
                    },
                }
            },
            evaluation_json={
                "benchmark_dataset_id": 44,
                "benchmark_score": {"total": 2, "passed": 2, "failed": 0},
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=561,
            script_id=42,
            model="gpt-5.4",
            acceptance_status="needs_review",
            acceptance_reason="benchmark_expectations_failed",
            samples_json=[],
            sample_summaries_json=[],
            profile_json={},
            generation_json={
                "generated_spec_repair_summary": {
                    "profile": "guardrails-instructor-inspired-generated-spec-repair-summary-v1",
                    "source": "generated_spec_validation",
                    "repair_attempt_count": 1,
                },
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.4",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.1",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "attempt_count": 3,
                    "duration_ms": 900,
                    "usage": {"input_tokens": 400, "output_tokens": 100, "total_tokens": 500},
                    "response_cache": {
                        "profile": "webarchiver-ai-provider-response-cache-event-v1",
                        "cache_hit": True,
                        "cache_write": False,
                        "provider_call_skipped": True,
                    },
                },
            },
            evaluation_json={
                "benchmark_score": {"total": 2, "passed": 1, "failed": 1},
                "evaluation_repair_summary": {
                    "profile": "guardrails-instructor-inspired-evaluation-repair-summary-v1",
                    "source": "evaluation_feedback",
                    "repair_attempt_count": 2,
                    "repair_cycle_count": 1,
                    "previous_feedback": {"url": "https://example.com/private"},
                },
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=562,
            script_id=43,
            model="gpt-5.5",
            acceptance_status="rejected",
            acceptance_reason="manual_reject",
            samples_json=[],
            sample_summaries_json=[],
            profile_json={},
            generation_json={},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.prompt_model_evaluation_scorecard(db, limit=25)

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1"
    assert result["input_run_count"] == 3
    assert result["profiled_run_count"] == 2
    assert result["unprofiled_run_count"] == 1
    assert result["ai_call_count"] == 4
    assert result["attributed_ai_call_count"] == 4
    assert result["unattributed_ai_call_count"] == 0
    assert result["acceptance_status_counts"] == {"accepted": 1, "needs_review": 1, "rejected": 1}
    assert result["benchmark_summary"] == {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-benchmark-summary-v1",
        "benchmark_score_run_count": 2,
        "benchmark_dataset_run_count": 1,
        "benchmark_total": 4,
        "benchmark_passed": 3,
        "benchmark_failed": 1,
        "benchmark_pass_rate": 0.75,
        "holdout_evidence": "present",
    }
    assert result["repair_pressure_summary"] == {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-repair-pressure-summary-v1",
        "repair_attempted_run_count": 1,
        "total_repair_attempt_count": 3,
        "evaluation_repair_cycle_count": 1,
    }
    assert result["prompt_model_profile_limit"] == 10
    assert result["prompt_model_profile_count"] == 4
    assert result["prompt_model_profile_total_count"] == 4
    assert result["prompt_model_profile_truncated"] is False
    assert result["prompt_model_profiles"] == [
        {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-profile-v1",
            "prompt_key": "webarchiver.generated_spec_v1",
            "prompt_version": "2026-05-12.1",
            "prompt_schema_name": "webarchiver_generated_spec_v1",
            "model": "gpt-5.4",
            "stage_count": 1,
            "stages": ["generation"],
            "run_count": 1,
            "ai_call_count": 1,
            "acceptance_status_counts": {"needs_review": 1},
            "accepted_run_count": 0,
            "needs_review_run_count": 1,
            "rejected_run_count": 0,
            "other_acceptance_run_count": 0,
            "unknown_acceptance_run_count": 0,
            "benchmark_score_run_count": 1,
            "benchmark_total": 2,
            "benchmark_passed": 1,
            "benchmark_failed": 1,
            "benchmark_pass_rate": 0.5,
            "repair_attempted_run_count": 1,
            "total_repair_attempt_count": 3,
            "evaluation_repair_cycle_count": 1,
            "total_input_tokens": 400,
            "total_output_tokens": 100,
            "total_tokens": 500,
            "total_attempt_count": 3,
            "total_duration_ms": 900,
            "response_cache_observed_count": 1,
            "cache_hit_count": 1,
            "cache_write_count": 0,
            "provider_call_skipped_count": 1,
            "experiment_readiness": "benchmark_backed",
        },
        {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-profile-v1",
            "prompt_key": "webarchiver.generated_spec_v1",
            "prompt_version": "2026-05-12.2",
            "prompt_schema_name": "webarchiver_generated_spec_v1",
            "model": "gpt-5.5",
            "stage_count": 1,
            "stages": ["generation"],
            "run_count": 1,
            "ai_call_count": 1,
            "acceptance_status_counts": {"accepted": 1},
            "accepted_run_count": 1,
            "needs_review_run_count": 0,
            "rejected_run_count": 0,
            "other_acceptance_run_count": 0,
            "unknown_acceptance_run_count": 0,
            "benchmark_score_run_count": 1,
            "benchmark_total": 2,
            "benchmark_passed": 2,
            "benchmark_failed": 0,
            "benchmark_pass_rate": 1.0,
            "repair_attempted_run_count": 0,
            "total_repair_attempt_count": 0,
            "evaluation_repair_cycle_count": 0,
            "total_input_tokens": 300,
            "total_output_tokens": 80,
            "total_tokens": 380,
            "total_attempt_count": 2,
            "total_duration_ms": 300,
            "response_cache_observed_count": 1,
            "cache_hit_count": 0,
            "cache_write_count": 1,
            "provider_call_skipped_count": 0,
            "experiment_readiness": "benchmark_backed",
        },
        {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-profile-v1",
            "prompt_key": "webarchiver.page_summary",
            "prompt_version": "2026-05-12.1",
            "prompt_schema_name": "webarchiver_page_summary",
            "model": "gpt-5.5",
            "stage_count": 1,
            "stages": ["sample_summary"],
            "run_count": 1,
            "ai_call_count": 1,
            "acceptance_status_counts": {"accepted": 1},
            "accepted_run_count": 1,
            "needs_review_run_count": 0,
            "rejected_run_count": 0,
            "other_acceptance_run_count": 0,
            "unknown_acceptance_run_count": 0,
            "benchmark_score_run_count": 1,
            "benchmark_total": 2,
            "benchmark_passed": 2,
            "benchmark_failed": 0,
            "benchmark_pass_rate": 1.0,
            "repair_attempted_run_count": 0,
            "total_repair_attempt_count": 0,
            "evaluation_repair_cycle_count": 0,
            "total_input_tokens": 20,
            "total_output_tokens": 5,
            "total_tokens": 25,
            "total_attempt_count": 1,
            "total_duration_ms": 50,
            "response_cache_observed_count": 0,
            "cache_hit_count": 0,
            "cache_write_count": 0,
            "provider_call_skipped_count": 0,
            "experiment_readiness": "benchmark_backed",
        },
        {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-profile-v1",
            "prompt_key": "webarchiver.site_profile",
            "prompt_version": "2026-05-12.1",
            "prompt_schema_name": "webarchiver_site_profile",
            "model": "gpt-5.5",
            "stage_count": 1,
            "stages": ["profile"],
            "run_count": 1,
            "ai_call_count": 1,
            "acceptance_status_counts": {"accepted": 1},
            "accepted_run_count": 1,
            "needs_review_run_count": 0,
            "rejected_run_count": 0,
            "other_acceptance_run_count": 0,
            "unknown_acceptance_run_count": 0,
            "benchmark_score_run_count": 1,
            "benchmark_total": 2,
            "benchmark_passed": 2,
            "benchmark_failed": 0,
            "benchmark_pass_rate": 1.0,
            "repair_attempted_run_count": 0,
            "total_repair_attempt_count": 0,
            "evaluation_repair_cycle_count": 0,
            "total_input_tokens": 100,
            "total_output_tokens": 20,
            "total_tokens": 120,
            "total_attempt_count": 1,
            "total_duration_ms": 100,
            "response_cache_observed_count": 0,
            "cache_hit_count": 0,
            "cache_write_count": 0,
            "provider_call_skipped_count": 0,
            "experiment_readiness": "benchmark_backed",
        },
    ]
    assert result["governance_readiness"] == {
        "profile": "mlflow-evidently-inspired-generated-prompt-model-governance-readiness-v1",
        "versioned_prompt_model_profile_count": 4,
        "benchmark_backed_prompt_model_profile_count": 4,
        "rollback_decision_source": "compact_recent_run_scorecard_only",
        "offline_replay_status": "not_configured",
        "holdout_dataset_status": "present",
    }
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert "<html>" not in dumped


def test_prompt_model_rollback_advisory_preview_recommends_observed_baseline_without_mutation() -> None:
    rows = [
        SimpleNamespace(
            id=570,
            model="gpt-5.5",
            acceptance_status="accepted",
            acceptance_reason="benchmark_expectations_passed",
            samples_json=[],
            sample_summaries_json=[],
            profile_json={},
            generation_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.1",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "attempt_count": 1,
                    "duration_ms": 200,
                    "usage": {"input_tokens": 200, "output_tokens": 50, "total_tokens": 250},
                }
            },
            evaluation_json={"benchmark_score": {"total": 4, "passed": 4, "failed": 0}},
            created_at=None,
        ),
        SimpleNamespace(
            id=571,
            model="gpt-5.5",
            acceptance_status="needs_review",
            acceptance_reason="benchmark_expectations_failed",
            samples_json=[{"url": "https://example.com/private", "html": "<html>must-not-copy</html>"}],
            sample_summaries_json=[],
            profile_json={},
            generation_json={
                "evaluation_repair_summary": {"previous_feedback": "must-not-copy"},
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.2",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "attempt_count": 3,
                    "duration_ms": 800,
                    "usage": {"input_tokens": 500, "output_tokens": 150, "total_tokens": 650},
                    "response_cache": {
                        "profile": "webarchiver-ai-provider-response-cache-event-v1",
                        "cache_hit": True,
                        "cache_write": False,
                        "provider_call_skipped": True,
                    },
                },
            },
            evaluation_json={
                "benchmark_score": {"total": 4, "passed": 1, "failed": 3},
                "evaluation_repair_summary": {
                    "repair_attempt_count": 2,
                    "repair_cycle_count": 1,
                    "previous_feedback": {"url": "https://example.com/private"},
                },
            },
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.prompt_model_rollback_advisory_preview(db, limit=25)

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1"
    assert result["input_run_limit"] == 25
    assert result["evaluated_prompt_model_profile_count"] == 2
    assert result["advisory_item_count"] == 1
    assert result["advisory_item_total_count"] == 1
    assert result["advisory_item_truncated"] is False
    assert result["advisory_action_counts"] == {"review_rollback_to_observed_baseline": 1}
    assert result["advisory_items"] == [
        {
            "profile": "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-item-v1",
            "prompt_key": "webarchiver.generated_spec_v1",
            "prompt_version": "2026-05-12.2",
            "prompt_schema_name": "webarchiver_generated_spec_v1",
            "model": "gpt-5.5",
            "run_count": 1,
            "ai_call_count": 1,
            "accepted_run_count": 0,
            "needs_review_run_count": 1,
            "rejected_run_count": 0,
            "benchmark_pass_rate": 0.25,
            "benchmark_score_run_count": 1,
            "total_repair_attempt_count": 2,
            "trigger_reasons": [
                "benchmark_pass_rate_below_threshold",
                "acceptance_failure_rate_high",
                "repair_attempt_pressure_high",
                "cached_provider_skip_observed",
            ],
            "recommended_action": "review_rollback_to_observed_baseline",
            "rollback_target": {
                "prompt_version": "2026-05-12.1",
                "benchmark_pass_rate": 1.0,
                "accepted_run_count": 1,
                "needs_review_run_count": 0,
                "rejected_run_count": 0,
                "total_repair_attempt_count": 0,
            },
            "rollback_priority_score": 100,
            "rollout_decision_written": False,
        }
    ]
    assert result["policy"]["preview_only"] is True
    assert result["policy"]["writes_rollout_decision"] is False
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert "<html>" not in dumped


def test_record_prompt_model_rollout_decision_writes_compact_idempotent_row_without_raw_payloads() -> None:
    db = _PromptModelRolloutDecisionDb()
    service = GeneratedScriptRunService()

    result = service.record_prompt_model_rollout_decision(
        db,
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider="Claude",
        decision="rollback",
        target_prompt_version="2026-05-12.1",
        evidence_source="rollback_advisory_preview",
        evidence_window_run_count=2,
        benchmark_pass_rate=0.25,
        accepted_run_count=0,
        needs_review_run_count=1,
        rejected_run_count=0,
        total_repair_attempt_count=2,
        decision_reason="benchmark_regression",
        decided_by="operator@example.com",
        source="ticket-123",
    )

    assert db.committed is True
    assert len(db.added) == 1
    row = db.added[0]
    assert row.prompt_key == "webarchiver.generated_spec_v1"
    assert row.provider == "claude"
    assert row.decision == "rollback"
    assert row.decision_status == "recorded"
    assert row.target_prompt_version == "2026-05-12.1"
    assert row.benchmark_pass_rate == 0.25
    assert row.decided_by_hash_prefix == hashlib.sha256(b"operator@example.com").hexdigest()[:16]
    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1"
    assert result["record_status"] == "inserted"
    assert result["rollout_config_changed"] is False
    assert result["decision"]["decision_key_hash_prefix"]
    dumped = json.dumps(result, sort_keys=True)
    assert "operator@example.com" not in dumped
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert "<html>" not in dumped

    second_db = _PromptModelRolloutDecisionDb(rows=db.added)
    second = service.record_prompt_model_rollout_decision(
        second_db,
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider="claude",
        decision="rollback",
        target_prompt_version="2026-05-12.1",
        evidence_source="rollback_advisory_preview",
        evidence_window_run_count=2,
        benchmark_pass_rate=0.25,
        accepted_run_count=0,
        needs_review_run_count=1,
        rejected_run_count=0,
        total_repair_attempt_count=2,
        decision_reason="benchmark_regression",
        decided_by="operator@example.com",
        source="ticket-123",
    )
    assert second_db.added == []
    assert second["record_status"] == "existing"


def test_prompt_model_rollout_decision_profile_returns_bounded_decision_counts() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            decision_key=f"decision:{index}",
            prompt_key="webarchiver.generated_spec_v1",
            prompt_version=f"2026-05-12.{index}",
            prompt_schema_name="webarchiver_generated_spec_v1",
            model="gpt-5.5",
            provider="claude",
            decision="rollback" if index < 2 else "hold",
            decision_status="recorded",
            target_prompt_version="2026-05-12.1" if index < 2 else None,
            evidence_source="rollback_advisory_preview",
            evidence_window_run_count=2,
            benchmark_pass_rate=0.25,
            accepted_run_count=0,
            needs_review_run_count=1,
            rejected_run_count=0,
            total_repair_attempt_count=2,
            decision_reason="benchmark_regression",
            decided_by_hash_prefix=f"operator{index}",
            source="ticket",
            created_at=created_at - timedelta(minutes=index),
        )
        for index in range(3)
    ]
    service = GeneratedScriptRunService()

    result = service.prompt_model_rollout_decision_profile(
        _PromptModelRolloutDecisionDb(rows=rows),
        limit=2,
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
        decision_status="recorded",
    )

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1"
    assert result["authoritative_rollout_decision_ledger"] is True
    assert result["decision_count"] == 2
    assert result["decision_truncated"] is True
    assert result["decision_counts"] == {"rollback": 2}
    assert result["decision_status_counts"] == {"recorded": 2}
    assert result["rollout_config_changed"] is False
    assert result["decisions"][0]["prompt_key"] == "webarchiver.generated_spec_v1"
    assert "not_prompt_config_writer" in result["limitations"]


def test_enqueue_prompt_model_offline_replay_work_items_from_rollback_advisory_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=801,
            script_id=81,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model="gpt-5.5",
            provider_id=None,
            provider_name=None,
            wire_api=None,
            acceptance_status="accepted",
            acceptance_reason=None,
            samples_json=[{"url": "https://example.com/private", "html": "<html>must-not-copy</html>"}],
            sample_summaries_json=[],
            profile_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.1",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "attempt_count": 1,
                    "duration_ms": 100,
                    "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
                }
            },
            generation_json={},
            evaluation_json={"benchmark_score": {"total": 4, "passed": 4, "failed": 0}, "benchmark_dataset_id": 10},
            lineage_json={},
            created_at=None,
        ),
        SimpleNamespace(
            id=802,
            script_id=82,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model="gpt-5.5",
            provider_id=None,
            provider_name=None,
            wire_api=None,
            acceptance_status="needs_review",
            acceptance_reason=None,
            samples_json=[{"url": "https://example.com/private-bad", "html": "<html>must-not-copy-bad</html>"}],
            sample_summaries_json=[],
            profile_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.2",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "attempt_count": 2,
                    "duration_ms": 200,
                    "usage": {"input_tokens": 200, "output_tokens": 80, "total_tokens": 280},
                    "response_cache": {"cache_hit": True, "provider_call_skipped": True},
                    "raw_prompt": "must-not-copy",
                }
            },
            generation_json={},
            evaluation_json={
                "benchmark_score": {"total": 4, "passed": 1, "failed": 3},
                "benchmark_dataset_id": 10,
                "evaluation_repair_summary": {"repair_attempt_count": 2, "repair_cycle_count": 1},
            },
            lineage_json={},
            created_at=None,
        ),
    ]
    db = _PromptModelOfflineReplayWorkItemDb(run_rows=rows)
    service = GeneratedScriptRunService()

    result = service.enqueue_prompt_model_offline_replay_work_items(db, limit=25)

    assert db.committed is True
    assert len(db.added) == 1
    row = db.added[0]
    assert row.prompt_key == "webarchiver.generated_spec_v1"
    assert row.prompt_version == "2026-05-12.2"
    assert row.replay_kind == "rollback_target_holdout_replay"
    assert row.replay_status == "pending"
    assert row.target_prompt_version == "2026-05-12.1"
    assert row.priority_score == 100
    assert row.trigger_reason_count == 4
    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1"
    assert result["candidate_advisory_item_count"] == 1
    assert result["inserted_work_item_count"] == 1
    assert result["existing_work_item_count"] == 0
    assert result["input_run_limit"] == 25
    assert result["work_item_profiles"][0]["work_item_key_hash_prefix"]
    assert result["execution_policy"]["offline_replay_executed"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert "<html>" not in dumped

    second_db = _PromptModelOfflineReplayWorkItemDb(run_rows=rows, work_rows=db.added)
    second = service.enqueue_prompt_model_offline_replay_work_items(second_db, limit=25)
    assert second_db.added == []
    assert second["inserted_work_item_count"] == 0
    assert second["existing_work_item_count"] == 1


def test_prompt_model_offline_replay_work_item_profile_returns_bounded_pending_items() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            work_item_key=f"offline-replay:{index}",
            prompt_key="webarchiver.generated_spec_v1",
            prompt_version=f"2026-05-12.{index}",
            prompt_schema_name="webarchiver_generated_spec_v1",
            model="gpt-5.5",
            provider=None,
            replay_kind="rollback_target_holdout_replay",
            replay_status="pending",
            priority_score=100 - index,
            target_prompt_version="2026-05-12.1",
            evidence_source="prompt_model_rollback_advisory_preview",
            trigger_reason_count=2,
            holdout_sample_count=1,
            candidate_run_count=1,
            work_item_json={},
            created_at=created_at - timedelta(minutes=index),
        )
        for index in range(3)
    ]
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_work_item_profile(
        _PromptModelOfflineReplayWorkItemDb(work_rows=rows),
        limit=2,
        replay_status="pending",
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
    )

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1"
    assert result["authoritative_offline_replay_work_item_ledger"] is True
    assert result["work_item_count"] == 2
    assert result["pending_work_item_count"] == 2
    assert result["work_item_truncated"] is True
    assert result["replay_status_counts"] == {"pending": 2}
    assert result["replay_kind_counts"] == {"rollback_target_holdout_replay": 2}
    assert result["offline_replay_executed"] is False
    assert "not_offline_replay_executor" in result["limitations"]


def test_prompt_model_offline_replay_execution_plan_profile_gates_on_holdout_package_without_raw_samples() -> None:
    run_rows = [
        SimpleNamespace(
            id=901,
            script_id=41,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="benchmark_expectations_failed",
            samples_json=[{"url": "https://private.example/sample", "html": "<html>must-not-copy</html>"}],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate", "prompt": "must-not-copy"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://private.example/template",
                        "success": True,
                        "result": {
                            "fields": {"title": "Template shell"},
                            "readability_signal": {"is_probably_readable": False, "template_noise_ratio": 0.9},
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "actual": 0.9, "passed": False},
                            ],
                            "schema_field_expectations": [],
                        },
                    }
                ],
            },
            created_at=None,
        )
    ]
    work_rows = [
        SimpleNamespace(
            work_item_key="offline-replay:ready",
            prompt_key="webarchiver.generated_spec_v1",
            prompt_version="2026-05-12.2",
            prompt_schema_name="webarchiver_generated_spec_v1",
            model="gpt-5.5",
            provider=None,
            replay_kind="rollback_target_holdout_replay",
            replay_status="pending",
            priority_score=100,
            target_prompt_version="2026-05-12.1",
            evidence_source="prompt_model_rollback_advisory_preview",
            trigger_reason_count=2,
            holdout_sample_count=1,
            candidate_run_count=1,
            work_item_json={"raw_url": "https://private.example/secret"},
            created_at=datetime(2026, 5, 25, tzinfo=timezone.utc),
        ),
        SimpleNamespace(
            work_item_key="offline-replay:blocked",
            prompt_key="webarchiver.generated_spec_v1",
            prompt_version="2026-05-12.3",
            prompt_schema_name="webarchiver_generated_spec_v1",
            model="gpt-5.5",
            provider=None,
            replay_kind="prompt_model_regression_replay",
            replay_status="pending",
            priority_score=80,
            target_prompt_version=None,
            evidence_source="prompt_model_rollback_advisory_preview",
            trigger_reason_count=1,
            holdout_sample_count=2,
            candidate_run_count=1,
            work_item_json={},
            created_at=datetime(2026, 5, 25, tzinfo=timezone.utc),
        ),
    ]
    label = GeneratedLearningSampleLabel(
        id=1,
        label_key="generated-learning-sample-label:first",
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_hash_prefix="a" * 16,
        label_json={"raw_field_value": "do-not-export"},
    )
    label.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)

    class _Db(_PromptModelOfflineReplayWorkItemDb):
        def __init__(self) -> None:
            super().__init__(run_rows=run_rows, work_rows=work_rows)
            self.label_rows = [label]

        def query(self, model):
            if model is GeneratedLearningSampleLabel:
                return _LearningSampleLabelQuery(self.label_rows)
            return super().query(model)

    service = GeneratedScriptRunService()
    result = service.prompt_model_offline_replay_execution_plan_profile(
        _Db(),
        limit=25,
        replay_status="pending",
        min_label_coverage_ratio=0.8,
        min_holdout_sample_count=1,
    )

    assert result["profile"] == "mlflow-delta-inspired-generated-prompt-model-offline-replay-execution-plan-profile-v1"
    assert result["ready_work_item_count"] == 1
    assert result["blocked_work_item_count"] == 1
    assert result["execution_readiness_counts"] == {
        "blocked_before_replay": 1,
        "ready_for_compact_metadata_replay": 1,
    }
    assert result["blocker_counts"] == {"work_item_holdout_count_exceeds_labeled_package": 1}
    assert result["holdout_package_summary"]["package_status"] == "package_ready"
    assert result["execution_plan_items"][0]["offline_replay_executed_by_endpoint"] is False
    assert result["execution_plan_items"][0]["payload_bytes_read_by_endpoint"] is False
    assert result["execution_policy"]["requires_holdout_dataset_package_ready"] is True
    assert "compact_holdout_dataset_package_gate" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://private.example" not in dumped
    assert "Template shell" not in dumped
    assert "must-not-copy" not in dumped
    assert "do-not-export" not in dumped


def test_claim_next_prompt_model_offline_replay_work_item_claims_pending_row_without_raw_payloads() -> None:
    claim_now = datetime(2026, 5, 25, 12, 0, tzinfo=timezone.utc)
    pending = SimpleNamespace(
        id=901,
        work_item_key="offline-replay:pending",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="pending",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=1,
        candidate_run_count=4,
        worker_id=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claimed_at=None,
        claim_expires_at=None,
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=0,
        work_item_json={
            "raw_prompt": "must-not-copy",
            "raw_url": "https://example.com/private",
            "raw_html": "<html>must-not-copy</html>",
        },
        created_at=claim_now - timedelta(minutes=5),
    )
    service = GeneratedScriptRunService()
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[pending])

    result = service.claim_next_prompt_model_offline_replay_work_item(
        db,
        worker_id="offline-worker-1",
        visibility_timeout_seconds=120,
        now=claim_now,
    )

    assert db.committed is True
    assert result["profile"] == "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-claim-next-v1"
    assert result["claim_next_result"] == "claimed"
    assert result["claim_token"]
    assert pending.replay_status == "claimed"
    assert pending.worker_id == "offline-worker-1"
    assert pending.claim_token_hash == hashlib.sha256(result["claim_token"].encode("utf-8")).hexdigest()
    assert pending.claim_token_hash_prefix == pending.claim_token_hash[:16]
    assert pending.claim_expires_at == claim_now + timedelta(seconds=120)
    assert pending.attempt_count == 1
    assert result["claim_token_hash_prefix"] == pending.claim_token_hash_prefix
    assert result["work_item"]["claim_token_hash_prefix"] == pending.claim_token_hash_prefix
    assert result["execution_policy"]["offline_replay_executed"] is False
    assert "claim_token_hash_only_persisted" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert pending.claim_token_hash not in dumped
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert "<html>" not in dumped


def test_claim_next_prompt_model_offline_replay_work_item_returns_idle_when_empty() -> None:
    service = GeneratedScriptRunService()

    result = service.claim_next_prompt_model_offline_replay_work_item(
        _PromptModelOfflineReplayWorkItemDb(work_rows=[]),
        worker_id="offline-worker-1",
        visibility_timeout_seconds=60,
        now=datetime(2026, 5, 25, tzinfo=timezone.utc),
    )

    assert result["claim_next_result"] == "no_pending_work_item"
    assert result["claim_token"] is None
    assert result["execution_policy"]["claim_only"] is True


def test_heartbeat_prompt_model_offline_replay_work_item_records_compact_progress_with_token_guard() -> None:
    heartbeat_at = datetime(2026, 5, 25, 12, 3, tzinfo=timezone.utc)
    claim_token = "claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=902,
        work_item_key="offline-replay:claimed",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=heartbeat_at - timedelta(minutes=2),
        claim_expires_at=heartbeat_at + timedelta(minutes=5),
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=1,
        work_item_json={"raw_url": "https://example.com/private"},
        created_at=heartbeat_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.heartbeat_prompt_model_offline_replay_work_item(
        db,
        work_item_id=902,
        worker_id="offline-worker-1",
        claim_token=claim_token,
        worker_stage="running_replay",
        progress_summary={
            "completed_sample_count": 3,
            "error_kind": "none",
            "raw_url": "https://example.com/private",
        },
        now=heartbeat_at,
    )

    assert db.committed is True
    assert result["profile"] == "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-heartbeat-v1"
    assert result["heartbeat_result"] == "recorded"
    assert row.last_heartbeat_at == heartbeat_at
    assert result["progress_summary"] == {"completed_sample_count": 3, "error_kind": "none"}
    dumped = json.dumps(result, sort_keys=True)
    assert claim_token_hash not in dumped
    assert "https://example.com" not in dumped
    assert "claim_token_hash_only_verified" in result["limitations"]


def test_heartbeat_prompt_model_offline_replay_work_item_rejects_bad_token_without_mutation() -> None:
    heartbeat_at = datetime(2026, 5, 25, 12, 3, tzinfo=timezone.utc)
    claim_token_hash = hashlib.sha256("correct-token".encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=903,
        work_item_key="offline-replay:claimed",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=heartbeat_at - timedelta(minutes=2),
        claim_expires_at=heartbeat_at + timedelta(minutes=5),
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=1,
        work_item_json={},
        created_at=heartbeat_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.heartbeat_prompt_model_offline_replay_work_item(
        db,
        work_item_id=903,
        worker_id="offline-worker-1",
        claim_token="wrong-token",
        worker_stage="running_replay",
        now=heartbeat_at,
    )

    assert result["heartbeat_result"] == "claim_token_mismatch"
    assert db.committed is False
    assert row.last_heartbeat_at is None
    assert row.claim_token_hash == claim_token_hash


def test_complete_prompt_model_offline_replay_work_item_records_terminal_status_and_clears_claim() -> None:
    completed_at = datetime(2026, 5, 25, 12, 5, tzinfo=timezone.utc)
    claim_token = "claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=904,
        work_item_key="offline-replay:claimed",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=completed_at - timedelta(minutes=2),
        claim_expires_at=completed_at + timedelta(minutes=5),
        last_heartbeat_at=completed_at - timedelta(minutes=1),
        completed_at=None,
        attempt_count=1,
        work_item_json={"raw_html": "<html>must-not-copy</html>"},
        created_at=completed_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.complete_prompt_model_offline_replay_work_item(
        db,
        work_item_id=904,
        worker_id="offline-worker-1",
        claim_token=claim_token,
        completion_status="completed",
        completion_summary={"score_pass_count": 10, "raw_url": "https://example.com/private"},
        now=completed_at,
    )

    assert db.committed is True
    assert result["profile"] == "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-completion-v1"
    assert result["completion_result"] == "completed"
    assert row.replay_status == "completed"
    assert row.completed_at == completed_at
    assert row.worker_id is None
    assert row.claim_token_hash is None
    assert row.claim_token_hash_prefix is None
    assert row.claim_expires_at is None
    assert result["completion_summary"] == {"score_pass_count": 10}
    assert "completion_record_only" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert claim_token_hash not in dumped
    assert "<html>" not in dumped
    assert "https://example.com" not in dumped


def test_reclaim_expired_prompt_model_offline_replay_work_items_requeues_or_fails_without_payloads() -> None:
    observed_at = datetime(2026, 5, 25, 12, 10, tzinfo=timezone.utc)
    expired_hash = hashlib.sha256(b"expired").hexdigest()
    exhausted_hash = hashlib.sha256(b"exhausted").hexdigest()
    active_hash = hashlib.sha256(b"active").hexdigest()
    expired = SimpleNamespace(
        id=905,
        work_item_key="offline-replay:expired",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=expired_hash,
        claim_token_hash_prefix=expired_hash[:16],
        claimed_at=observed_at - timedelta(minutes=20),
        claim_expires_at=observed_at - timedelta(minutes=1),
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=1,
        work_item_json={"raw_url": "https://example.com/private"},
        created_at=observed_at - timedelta(minutes=30),
    )
    exhausted = SimpleNamespace(**{**expired.__dict__, "id": 906, "work_item_key": "offline-replay:exhausted"})
    exhausted.claim_token_hash = exhausted_hash
    exhausted.claim_token_hash_prefix = exhausted_hash[:16]
    exhausted.attempt_count = 3
    active = SimpleNamespace(**{**expired.__dict__, "id": 907, "work_item_key": "offline-replay:active"})
    active.claim_token_hash = active_hash
    active.claim_token_hash_prefix = active_hash[:16]
    active.claim_expires_at = observed_at + timedelta(minutes=5)
    active.attempt_count = 1
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[expired, exhausted, active])
    service = GeneratedScriptRunService()

    result = service.reclaim_expired_prompt_model_offline_replay_work_items(
        db,
        limit=10,
        max_attempt_count=3,
        now=observed_at,
    )

    assert db.committed is True
    assert result["profile"] == "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-expired-claim-reclaim-v1"
    assert result["reclaimed_work_item_count"] == 1
    assert result["failed_work_item_count"] == 1
    assert result["active_claim_count"] == 1
    assert expired.replay_status == "pending"
    assert expired.claim_token_hash is None
    assert exhausted.replay_status == "failed"
    assert exhausted.completed_at == observed_at
    assert active.replay_status == "claimed"
    assert active.claim_token_hash == active_hash
    dumped = json.dumps(result, sort_keys=True)
    assert expired_hash not in dumped
    assert exhausted_hash not in dumped
    assert "https://example.com" not in dumped


def test_record_prompt_model_offline_replay_result_writes_compact_token_checked_ledger() -> None:
    recorded_at = datetime(2026, 5, 25, 12, 7, tzinfo=timezone.utc)
    claim_token = "claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=908,
        work_item_key="offline-replay:claimed",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider="claude",
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=recorded_at - timedelta(minutes=2),
        claim_expires_at=recorded_at + timedelta(minutes=5),
        last_heartbeat_at=recorded_at - timedelta(minutes=1),
        completed_at=None,
        attempt_count=1,
        work_item_json={"raw_prompt": "must-not-copy"},
        created_at=recorded_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.record_prompt_model_offline_replay_result(
        db,
        work_item_id=908,
        worker_id="offline-worker-1",
        claim_token=claim_token,
        result_status="passed",
        replayed_sample_count=10,
        passed_sample_count=9,
        failed_sample_count=1,
        error_count=0,
        evidence_source="offline_replay_worker",
        artifact_digest_prefix="abcdef1234",
        result_summary={"score_pass_count": 9, "raw_url": "https://example.com/private"},
        now=recorded_at,
    )

    assert db.committed is True
    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-offline-replay-result-record-v1"
    assert result["record_result"] == "recorded"
    assert len(db.added) == 1
    result_row = db.added[0]
    assert isinstance(result_row, GeneratedPromptModelOfflineReplayResult)
    assert result_row.work_item_id == 908
    assert result_row.prompt_key == "webarchiver.generated_spec_v1"
    assert result_row.result_status == "passed"
    assert result_row.replayed_sample_count == 10
    assert result_row.passed_sample_count == 9
    assert result_row.failed_sample_count == 1
    assert result_row.score_pass_rate == 0.9
    assert result_row.artifact_digest_prefix == "abcdef1234"
    assert result_row.claim_token_hash_prefix == claim_token_hash[:16]
    assert result["execution_policy"]["offline_replay_executed_by_endpoint"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert claim_token_hash not in dumped
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped


def test_record_prompt_model_offline_replay_result_rejects_bad_token_without_ledger_write() -> None:
    recorded_at = datetime(2026, 5, 25, 12, 7, tzinfo=timezone.utc)
    claim_token_hash = hashlib.sha256("correct-token".encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=909,
        work_item_key="offline-replay:claimed",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=recorded_at - timedelta(minutes=2),
        claim_expires_at=recorded_at + timedelta(minutes=5),
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=1,
        work_item_json={},
        created_at=recorded_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.record_prompt_model_offline_replay_result(
        db,
        work_item_id=909,
        worker_id="offline-worker-1",
        claim_token="wrong-token",
        result_status="failed",
        replayed_sample_count=1,
        now=recorded_at,
    )

    assert result["record_result"] == "claim_token_mismatch"
    assert db.added == []
    assert db.committed is False


def test_process_claimed_prompt_model_offline_replay_work_item_records_result_and_completes() -> None:
    processed_at = datetime(2026, 5, 25, 12, 8, tzinfo=timezone.utc)
    claim_token = "claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=910,
        work_item_key="offline-replay:claimed-process",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=processed_at - timedelta(minutes=2),
        claim_expires_at=processed_at + timedelta(minutes=5),
        last_heartbeat_at=processed_at - timedelta(minutes=1),
        completed_at=None,
        attempt_count=1,
        work_item_json={
            "benchmark_pass_rate": 0.9,
            "raw_prompt": "must-not-copy",
            "raw_url": "https://example.com/private",
            "raw_html": "<html>must-not-copy</html>",
        },
        created_at=processed_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.process_claimed_prompt_model_offline_replay_work_item(
        db,
        work_item_id=910,
        worker_id="offline-worker-1",
        claim_token=claim_token,
        complete=True,
        min_pass_rate=0.8,
        now=processed_at,
    )

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-process-claimed-v1"
    assert result["process_result"] == "metadata_replay_passed"
    assert result["replay_counts"]["replayed_sample_count"] == 10
    assert result["replay_counts"]["passed_sample_count"] == 9
    assert result["result_record"]["record_result"] == "recorded"
    assert result["completion_record"]["completion_result"] == "completed"
    assert row.replay_status == "completed"
    assert row.claim_token_hash is None
    result_rows = [added for added in db.added if isinstance(added, GeneratedPromptModelOfflineReplayResult)]
    assert len(result_rows) == 1
    assert result_rows[0].evidence_source == "compact_metadata_offline_replay_processor"
    assert result_rows[0].score_pass_rate == 0.9
    assert result["execution_policy"]["compact_metadata_replay_processed"] is True
    assert result["execution_policy"]["payload_bytes_read_by_endpoint"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert claim_token_hash not in dumped
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert "<html>" not in dumped


def test_process_claimed_prompt_model_offline_replay_work_item_rejects_bad_token_without_writes() -> None:
    processed_at = datetime(2026, 5, 25, 12, 8, tzinfo=timezone.utc)
    claim_token_hash = hashlib.sha256("correct-token".encode("utf-8")).hexdigest()
    row = SimpleNamespace(
        id=911,
        work_item_key="offline-replay:claimed-process-bad-token",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="claimed",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id="offline-worker-1",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=processed_at - timedelta(minutes=2),
        claim_expires_at=processed_at + timedelta(minutes=5),
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=1,
        work_item_json={"benchmark_pass_rate": 0.9},
        created_at=processed_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.process_claimed_prompt_model_offline_replay_work_item(
        db,
        work_item_id=911,
        worker_id="offline-worker-1",
        claim_token="wrong-token",
        now=processed_at,
    )

    assert result["process_result"] == "claim_token_mismatch"
    assert result["result_record"] is None
    assert result["completion_record"] is None
    assert db.added == []
    assert row.replay_status == "claimed"
    assert row.claim_token_hash == claim_token_hash


def test_prompt_model_offline_replay_worker_tick_claims_processes_and_hides_raw_claim_token() -> None:
    tick_at = datetime(2026, 5, 25, 12, 9, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=912,
        work_item_key="offline-replay:pending-worker-tick",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.2",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        replay_status="pending",
        priority_score=100,
        target_prompt_version="2026-05-12.1",
        evidence_source="prompt_model_rollback_advisory_preview",
        trigger_reason_count=2,
        holdout_sample_count=10,
        candidate_run_count=4,
        worker_id=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claimed_at=None,
        claim_expires_at=None,
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=0,
        work_item_json={
            "benchmark_pass_rate": 0.9,
            "raw_prompt": "must-not-copy",
            "raw_url": "https://example.com/private",
        },
        created_at=tick_at - timedelta(minutes=5),
    )
    db = _PromptModelOfflineReplayWorkItemDb(work_rows=[row])
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_worker_tick(
        db,
        worker_id="offline-worker-1",
        visibility_timeout_seconds=120,
        complete=True,
        min_pass_rate=0.8,
        now=tick_at,
    )

    assert result["profile"] == "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1"
    assert result["worker_tick_result"] == "metadata_replay_passed"
    assert result["claim_token_returned"] is False
    assert "claim_token" not in result["claim_result"]
    assert result["process_result"]["process_result"] == "metadata_replay_passed"
    assert row.replay_status == "completed"
    assert row.claim_token_hash is None
    result_rows = [added for added in db.added if isinstance(added, GeneratedPromptModelOfflineReplayResult)]
    assert len(result_rows) == 1
    assert result_rows[0].passed_sample_count == 9
    assert result["execution_policy"]["process_claimed_called"] is True
    dumped = json.dumps(result, sort_keys=True)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert "claim-token" not in dumped


def test_prompt_model_offline_replay_worker_tick_returns_idle_without_claim_token() -> None:
    tick_at = datetime(2026, 5, 25, 12, 9, tzinfo=timezone.utc)
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_worker_tick(
        _PromptModelOfflineReplayWorkItemDb(work_rows=[]),
        worker_id="offline-worker-1",
        visibility_timeout_seconds=120,
        now=tick_at,
    )

    assert result["worker_tick_result"] == "no_pending_work_item"
    assert result["claim_token_returned"] is False
    assert "claim_token" not in result["claim_result"]
    assert result["process_result"] is None
    assert result["execution_policy"]["process_claimed_called"] is False


def test_prompt_model_offline_replay_result_profile_returns_bounded_results() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            result_key=f"offline-replay-result:{index}",
            work_item_id=900 + index,
            work_item_key_hash_prefix=f"hash{index}",
            prompt_key="webarchiver.generated_spec_v1",
            prompt_version=f"2026-05-12.{index}",
            prompt_schema_name="webarchiver_generated_spec_v1",
            model="gpt-5.5",
            provider=None,
            replay_kind="rollback_target_holdout_replay",
            result_status="passed",
            replayed_sample_count=10,
            passed_sample_count=9,
            failed_sample_count=1,
            error_count=0,
            score_pass_rate=0.9,
            evidence_source="offline_replay_worker",
            artifact_digest_prefix="abc",
            worker_id_hash_prefix="workerhash",
            claim_token_hash_prefix="claimhash",
            result_json={},
            created_at=created_at - timedelta(minutes=index),
        )
        for index in range(3)
    ]
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_result_profile(
        _PromptModelOfflineReplayWorkItemDb(result_rows=rows),
        limit=2,
        result_status="passed",
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
    )

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-offline-replay-result-profile-v1"
    assert result["authoritative_offline_replay_result_ledger"] is True
    assert result["result_count"] == 2
    assert result["result_truncated"] is True
    assert result["result_status_counts"] == {"passed": 2}
    assert result["offline_replay_executed_by_endpoint"] is False
    assert "not_offline_replay_executor" in result["limitations"]


def test_prompt_model_offline_replay_rollout_gate_profile_blocks_and_allows_from_result_ledger() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            result_key="offline-replay-result:good",
            work_item_id=910,
            work_item_key_hash_prefix="hash-good",
            prompt_key="webarchiver.generated_spec_v1",
            prompt_version="2026-05-12.good",
            prompt_schema_name="webarchiver_generated_spec_v1",
            model="gpt-5.5",
            provider=None,
            replay_kind="rollback_target_holdout_replay",
            result_status="passed",
            replayed_sample_count=10,
            passed_sample_count=9,
            failed_sample_count=1,
            error_count=0,
            score_pass_rate=0.9,
            evidence_source="offline_replay_worker",
            artifact_digest_prefix="abc",
            worker_id_hash_prefix="workerhash",
            claim_token_hash_prefix="claimhash",
            result_json={},
            created_at=created_at,
        ),
        SimpleNamespace(
            result_key="offline-replay-result:bad",
            work_item_id=911,
            work_item_key_hash_prefix="hash-bad",
            prompt_key="webarchiver.generated_spec_v1",
            prompt_version="2026-05-12.bad",
            prompt_schema_name="webarchiver_generated_spec_v1",
            model="gpt-5.5",
            provider=None,
            replay_kind="rollback_target_holdout_replay",
            result_status="failed",
            replayed_sample_count=10,
            passed_sample_count=5,
            failed_sample_count=4,
            error_count=1,
            score_pass_rate=0.5,
            evidence_source="offline_replay_worker",
            artifact_digest_prefix="def",
            worker_id_hash_prefix="workerhash",
            claim_token_hash_prefix="claimhash",
            result_json={},
            created_at=created_at - timedelta(minutes=1),
        ),
    ]
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_rollout_gate_profile(
        _PromptModelOfflineReplayWorkItemDb(result_rows=rows),
        limit=20,
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
        min_result_count=1,
        min_replayed_sample_count=5,
        min_pass_rate=0.8,
        max_error_rate=0.05,
    )

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-offline-replay-rollout-gate-profile-v1"
    assert result["rollout_config_changed"] is False
    assert result["rollout_decision_written"] is False
    assert result["rollout_gate_decision_counts"] == {
        "eligible_for_rollout_review": 1,
        "blocked_by_offline_replay_results": 1,
    }
    good, bad = result["gate_profiles"]
    assert good["prompt_version"] == "2026-05-12.good"
    assert good["rollout_gate_decision"] == "eligible_for_rollout_review"
    assert good["pass_rate"] == 0.9
    assert bad["prompt_version"] == "2026-05-12.bad"
    assert bad["rollout_gate_decision"] == "blocked_by_offline_replay_results"
    assert "pass_rate_below_threshold" in bad["blockers"]
    assert "error_rate_above_threshold" in bad["blockers"]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://example.com" not in dumped
    assert "not_prompt_config_writer" in result["limitations"]


def test_prompt_model_offline_replay_rollout_decision_controller_records_when_apply_and_gate_passes() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    result_row = SimpleNamespace(
        result_key="offline-replay-result:good",
        work_item_id=912,
        work_item_key_hash_prefix="hash-good",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.good",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        result_status="passed",
        replayed_sample_count=10,
        passed_sample_count=9,
        failed_sample_count=1,
        error_count=0,
        score_pass_rate=0.9,
        evidence_source="offline_replay_worker",
        artifact_digest_prefix="abc",
        worker_id_hash_prefix="workerhash",
        claim_token_hash_prefix="claimhash",
        result_json={"raw_url": "https://example.com/private"},
        created_at=created_at,
    )
    db = _PromptModelOfflineReplayWorkItemDb(result_rows=[result_row])
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_rollout_decision_controller(
        db,
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.good",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        apply=True,
        decision="promote",
        decided_by="operator@example.com",
        min_replayed_sample_count=5,
        min_pass_rate=0.8,
        max_error_rate=0.05,
    )

    assert result["profile"] == "mlflow-evidently-inspired-generated-prompt-model-offline-replay-rollout-decision-controller-v1"
    assert result["controller_decision"] == "rollout_decision_recorded"
    assert result["rollout_decision_written"] is True
    decision_rows = [row for row in db.added if isinstance(row, GeneratedPromptModelRolloutDecision)]
    assert len(decision_rows) == 1
    decision = decision_rows[0]
    assert decision.prompt_key == "webarchiver.generated_spec_v1"
    assert decision.prompt_version == "2026-05-12.good"
    assert decision.decision == "promote"
    assert decision.decision_status == "approved"
    assert decision.evidence_source == "offline_replay_rollout_gate"
    assert decision.benchmark_pass_rate == 0.9
    assert decision.accepted_run_count == 9
    assert decision.rejected_run_count == 1
    dumped = json.dumps(result, sort_keys=True)
    assert "operator@example.com" not in dumped
    assert "https://example.com" not in dumped
    assert result["rollout_config_changed"] is False


def test_prompt_model_offline_replay_rollout_decision_controller_dry_run_does_not_write() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    result_row = SimpleNamespace(
        result_key="offline-replay-result:good",
        work_item_id=913,
        work_item_key_hash_prefix="hash-good",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.good",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        result_status="passed",
        replayed_sample_count=10,
        passed_sample_count=9,
        failed_sample_count=1,
        error_count=0,
        score_pass_rate=0.9,
        evidence_source="offline_replay_worker",
        artifact_digest_prefix="abc",
        worker_id_hash_prefix="workerhash",
        claim_token_hash_prefix="claimhash",
        result_json={},
        created_at=created_at,
    )
    db = _PromptModelOfflineReplayWorkItemDb(result_rows=[result_row])
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_rollout_decision_controller(
        db,
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.good",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        apply=False,
        min_replayed_sample_count=5,
    )

    assert result["controller_decision"] == "rollout_decision_recommended"
    assert result["rollout_decision_written"] is False
    assert db.added == []


def test_prompt_model_offline_replay_rollout_decision_controller_blocks_failed_gate() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    result_row = SimpleNamespace(
        result_key="offline-replay-result:bad",
        work_item_id=914,
        work_item_key_hash_prefix="hash-bad",
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.bad",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        provider=None,
        replay_kind="rollback_target_holdout_replay",
        result_status="failed",
        replayed_sample_count=10,
        passed_sample_count=5,
        failed_sample_count=4,
        error_count=1,
        score_pass_rate=0.5,
        evidence_source="offline_replay_worker",
        artifact_digest_prefix="abc",
        worker_id_hash_prefix="workerhash",
        claim_token_hash_prefix="claimhash",
        result_json={},
        created_at=created_at,
    )
    db = _PromptModelOfflineReplayWorkItemDb(result_rows=[result_row])
    service = GeneratedScriptRunService()

    result = service.prompt_model_offline_replay_rollout_decision_controller(
        db,
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.bad",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        apply=True,
        min_replayed_sample_count=5,
        min_pass_rate=0.8,
        max_error_rate=0.05,
    )

    assert result["controller_decision"] == "blocked_by_offline_replay_results_apply_blocked"
    assert "pass_rate_below_threshold" in result["blockers"]
    assert result["rollout_decision_written"] is False
    assert db.added == []


def test_ai_call_usage_scorecard_reports_operator_supplied_price_estimate() -> None:
    rows = [
        SimpleNamespace(
            id=551,
            samples_json=[],
            sample_summaries_json=[],
            profile_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.site_profile",
                    "attempt_count": 1,
                    "duration_ms": 100,
                    "usage": {"input_tokens": 1_000_000, "output_tokens": 500_000, "total_tokens": 1_500_000},
                }
            },
            generation_json={},
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.ai_call_usage_scorecard(
        db,
        limit=25,
        input_token_price_usd_per_million=2.5,
        output_token_price_usd_per_million=10.0,
    )

    assert result["price_estimate_summary"] == {
        "profile": "openai-responses-generated-ai-call-price-estimate-summary-v1",
        "estimate_status": "configured",
        "price_source": "operator_supplied_query_parameters",
        "price_scope": "recent_input_run_window",
        "authoritative_price_table": False,
        "input_token_price_usd_per_million": 2.5,
        "output_token_price_usd_per_million": 10.0,
        "total_input_tokens": 1_000_000,
        "total_output_tokens": 500_000,
        "estimated_input_cost_usd": 2.5,
        "estimated_output_cost_usd": 5.0,
        "estimated_total_cost_usd": 7.5,
        "enforcement": "scorecard_only",
    }


class _QuotaLedgerQuery:
    def __init__(
        self,
        rows: list[object] | None = None,
        ledger_rows: list[object] | None = None,
        aggregate_rows: list[object] | None = None,
    ) -> None:
        self._rows = list(rows or [])
        self._ledger_rows = list(ledger_rows or [])
        self._aggregate_rows = list(aggregate_rows or [])
        self._quota_entry_key: str | None = None
        self._created_at_min: datetime | None = None

    def order_by(self, *_args):
        return self

    def limit(self, limit: int):
        self._rows = self._rows[:limit]
        return self

    def all(self):
        return self._rows

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        if field_name == "quota_entry_key":
            self._quota_entry_key = getattr(right, "value", None)
        if field_name == "created_at":
            self._created_at_min = getattr(right, "value", None)
        return self

    def first(self):
        for row in self._ledger_rows:
            if getattr(row, "quota_entry_key", None) == self._quota_entry_key:
                return row
        return None

    def one(self):
        rows = self._aggregate_rows
        if self._created_at_min is not None:
            rows = [row for row in rows if getattr(row, "created_at", None) >= self._created_at_min]
        return sum(int(getattr(row, "total_tokens", 0) or 0) for row in rows), len(rows)


class _QuotaLedgerDb:
    def __init__(self, rows: list[object], ledger_rows: list[object] | None = None) -> None:
        self.rows = rows
        self.ledger_rows = list(ledger_rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, *models):
        model = models[0]
        if model is GeneratedScriptRun:
            return _QuotaLedgerQuery(rows=self.rows)
        if model is GeneratedAiCallQuotaLedger:
            return _QuotaLedgerQuery(ledger_rows=[*self.ledger_rows, *self.added])
        if len(models) > 1 or not isinstance(model, type):
            return _QuotaLedgerQuery(aggregate_rows=[*self.ledger_rows, *self.added])
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 900 + len(self.added)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _PriceVersionQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)
        self._price_version_key: str | None = None
        self._provider: str | None = None
        self._model: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "price_version_key":
            self._price_version_key = value
        if field_name == "provider":
            self._provider = value
        if field_name == "model":
            self._model = value
        return self

    def first(self):
        for row in self._rows:
            if getattr(row, "price_version_key", None) == self._price_version_key:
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
        if self._provider is not None:
            rows = [row for row in rows if getattr(row, "provider", None) == self._provider]
        if self._model is not None:
            rows = [row for row in rows if getattr(row, "model", None) == self._model]
        return rows


class _PriceVersionDb:
    def __init__(self, rows: list[object] | None = None) -> None:
        self.rows = list(rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedAiProviderPriceVersion:
            return _PriceVersionQuery([*self.rows, *self.added])
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1000 + len(self.added)
        row.created_at = getattr(row, "created_at", None)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _BillingReconciliationQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)
        self._reconciliation_key: str | None = None
        self._provider: str | None = None
        self._currency: str | None = None
        self._status: str | None = None
        self._created_at_min = None
        self._created_at_max = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        operator_name = getattr(getattr(expression, "operator", None), "__name__", "")
        if field_name == "reconciliation_key":
            self._reconciliation_key = value
        if field_name == "provider":
            self._provider = value
        if field_name == "currency":
            self._currency = value
        if field_name == "status":
            self._status = value
        if field_name == "created_at":
            if operator_name == "ge":
                self._created_at_min = value
            if operator_name == "lt":
                self._created_at_max = value
        return self

    def first(self):
        for row in self._filtered_rows():
            if getattr(row, "reconciliation_key", None) == self._reconciliation_key:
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
        if self._provider is not None:
            rows = [row for row in rows if getattr(row, "provider", None) == self._provider]
        if self._currency is not None:
            rows = [row for row in rows if getattr(row, "currency", None) == self._currency]
        if self._status is not None:
            rows = [row for row in rows if getattr(row, "status", None) == self._status]
        if self._created_at_min is not None:
            rows = [row for row in rows if getattr(row, "created_at", None) >= self._created_at_min]
        if self._created_at_max is not None:
            rows = [row for row in rows if getattr(row, "created_at", None) < self._created_at_max]
        return rows


class _BillingReconciliationDb:
    def __init__(
        self,
        *,
        ledger_rows: list[object] | None = None,
        price_rows: list[object] | None = None,
        reconciliation_rows: list[object] | None = None,
    ) -> None:
        self.ledger_rows = list(ledger_rows or [])
        self.price_rows = list(price_rows or [])
        self.reconciliation_rows = list(reconciliation_rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedAiCallQuotaLedger:
            return _BillingReconciliationQuery(self.ledger_rows)
        if model is GeneratedAiProviderPriceVersion:
            return _BillingReconciliationQuery(self.price_rows)
        if model is GeneratedAiProviderBillingReconciliation:
            return _BillingReconciliationQuery([*self.reconciliation_rows, *self.added])
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1200 + len(self.added)
        row.created_at = getattr(row, "created_at", None)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _BudgetApprovalQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)
        self._approval_key: str | None = None
        self._budget_scope: str | None = None
        self._approval_status: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "approval_key":
            self._approval_key = value
        if field_name == "budget_scope":
            self._budget_scope = value
        if field_name == "approval_status":
            self._approval_status = value
        return self

    def first(self):
        for row in self._filtered_rows():
            if getattr(row, "approval_key", None) == self._approval_key:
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
        if self._budget_scope is not None:
            rows = [row for row in rows if getattr(row, "budget_scope", None) == self._budget_scope]
        if self._approval_status is not None:
            rows = [row for row in rows if getattr(row, "approval_status", None) == self._approval_status]
        return rows


class _BudgetApprovalDb:
    def __init__(self, rows: list[object] | None = None) -> None:
        self.rows = list(rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedAiBudgetApproval:
            return _BudgetApprovalQuery([*self.rows, *self.added])
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1300 + len(self.added)
        row.created_at = getattr(row, "created_at", None)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _PromptModelRolloutDecisionQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = list(rows)
        self._decision_key: str | None = None
        self._prompt_key: str | None = None
        self._model: str | None = None
        self._decision_status: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        if field_name == "decision_key":
            self._decision_key = value
        if field_name == "prompt_key":
            self._prompt_key = value
        if field_name == "model":
            self._model = value
        if field_name == "decision_status":
            self._decision_status = value
        return self

    def first(self):
        for row in self._filtered_rows():
            if getattr(row, "decision_key", None) == self._decision_key:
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
        if self._prompt_key is not None:
            rows = [row for row in rows if getattr(row, "prompt_key", None) == self._prompt_key]
        if self._model is not None:
            rows = [row for row in rows if getattr(row, "model", None) == self._model]
        if self._decision_status is not None:
            rows = [row for row in rows if getattr(row, "decision_status", None) == self._decision_status]
        return rows


class _PromptModelRolloutDecisionDb:
    def __init__(self, rows: list[object] | None = None) -> None:
        self.rows = list(rows or [])
        self.added: list[object] = []
        self.committed = False

    def query(self, model):
        if model is GeneratedPromptModelRolloutDecision:
            return _PromptModelRolloutDecisionQuery([*self.rows, *self.added])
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
        if model is GeneratedLearningSampleLabel:
            added = [row for row in self.added if isinstance(row, GeneratedLearningSampleLabel)]
            return _LearningSampleLabelQuery([*self.rows, *added])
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
        if model is GeneratedLearningSnapshotManifest:
            rows = [row for row in self.rows if isinstance(row, GeneratedLearningSnapshotManifest)]
            added = [row for row in self.added if isinstance(row, GeneratedLearningSnapshotManifest)]
            return _LearningSnapshotManifestQuery([*rows, *added])
        if model is GeneratedLearningSnapshotExportWorkItem:
            rows = [row for row in self.rows if isinstance(row, GeneratedLearningSnapshotExportWorkItem)]
            added = [row for row in self.added if isinstance(row, GeneratedLearningSnapshotExportWorkItem)]
            return _LearningSnapshotExportWorkItemQuery([*rows, *added])
        if model is GeneratedLearningSnapshotExportResult:
            rows = [row for row in self.rows if isinstance(row, GeneratedLearningSnapshotExportResult)]
            added = [row for row in self.added if isinstance(row, GeneratedLearningSnapshotExportResult)]
            return _LearningSnapshotExportResultQuery([*rows, *added])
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
        if model is GeneratedPromptModelOfflineReplayWorkItem:
            work_added = [row for row in self.added if isinstance(row, GeneratedPromptModelOfflineReplayWorkItem)]
            return _PromptModelOfflineReplayWorkItemQuery([*self.work_rows, *work_added])
        if model is GeneratedPromptModelOfflineReplayResult:
            result_added = [row for row in self.added if isinstance(row, GeneratedPromptModelOfflineReplayResult)]
            return _PromptModelOfflineReplayWorkItemQuery([*self.result_rows, *result_added])
        if model is GeneratedPromptModelRolloutDecision:
            decision_added = [row for row in self.added if isinstance(row, GeneratedPromptModelRolloutDecision)]
            return _PromptModelOfflineReplayWorkItemQuery([*self.decision_rows, *decision_added])
        raise AssertionError(f"unexpected model: {model}")

    def add(self, row) -> None:
        row.id = 1500 + len(self.added)
        row.created_at = getattr(row, "created_at", None) or datetime(2026, 5, 25, tzinfo=timezone.utc)
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True


class _BudgetApprovalEnforcementQuery:
    def __init__(self, rows: list[object], *, aggregate: bool = False) -> None:
        self._rows = list(rows)
        self._aggregate = aggregate
        self._budget_scope: str | None = None
        self._approval_status: str | None = None
        self._created_at_min: datetime | None = None
        self._provider: str | None = None
        self._model: str | None = None

    def filter(self, expression):
        left = getattr(expression, "left", None)
        right = getattr(expression, "right", None)
        field_name = getattr(left, "key", None) or getattr(left, "name", None)
        value = getattr(right, "value", None)
        operator_name = getattr(getattr(expression, "operator", None), "__name__", "")
        if field_name == "budget_scope":
            self._budget_scope = value
        elif field_name == "approval_status":
            self._approval_status = value
        elif field_name == "created_at" and operator_name == "ge":
            self._created_at_min = value
        elif field_name == "provider":
            self._provider = value
        elif field_name == "model":
            self._model = value
        return self

    def order_by(self, *_args):
        return self

    def limit(self, limit: int):
        self._rows = self._filtered_rows()[:limit]
        return self

    def all(self):
        return self._filtered_rows()

    def one(self):
        rows = self._filtered_rows()
        return sum(int(getattr(row, "total_tokens", 0) or 0) for row in rows), len(rows)

    def _filtered_rows(self):
        rows = self._rows
        if self._budget_scope is not None:
            rows = [row for row in rows if getattr(row, "budget_scope", None) == self._budget_scope]
        if self._approval_status is not None:
            rows = [row for row in rows if getattr(row, "approval_status", None) == self._approval_status]
        if self._created_at_min is not None:
            rows = [row for row in rows if getattr(row, "created_at", None) >= self._created_at_min]
        if self._provider is not None:
            rows = [row for row in rows if getattr(row, "provider", None) == self._provider]
        if self._model is not None:
            rows = [row for row in rows if getattr(row, "model", None) == self._model]
        return rows


class _BudgetApprovalEnforcementDb:
    def __init__(self, *, approval_rows: list[object] | None = None, ledger_rows: list[object] | None = None) -> None:
        self.approval_rows = list(approval_rows or [])
        self.ledger_rows = list(ledger_rows or [])

    def query(self, *models):
        model = models[0]
        if model is GeneratedAiBudgetApproval:
            return _BudgetApprovalEnforcementQuery(self.approval_rows)
        if len(models) > 1 or not isinstance(model, type):
            return _BudgetApprovalEnforcementQuery(self.ledger_rows, aggregate=True)
        raise AssertionError(f"unexpected model: {model}")


def test_record_ai_call_quota_ledger_writes_compact_idempotent_rows_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=601,
            provider="claude",
            samples_json=[{"url": "https://example.com/private", "html": "<html>must-not-copy</html>"}],
            sample_summaries_json=[],
            profile_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.site_profile",
                    "prompt_version": "2026-05-12.1",
                    "prompt_schema_name": "webarchiver_site_profile",
                    "attempt_count": 1,
                    "duration_ms": 125,
                    "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
                    "runtime_budget": {"profile": "webarchiver-ai-provider-runtime-budget-gate-v1"},
                    "response_cache": {
                        "profile": "webarchiver-ai-provider-response-cache-event-v1",
                        "cache_hit": False,
                        "provider_call_skipped": False,
                    },
                    "raw_prompt": "must-not-copy",
                }
            },
            generation_json={
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": "webarchiver.script_generation_plan",
                    "prompt_version": "2026-05-12.3",
                    "prompt_schema_name": "webarchiver_script_generation_plan",
                    "attempt_count": 0,
                    "duration_ms": 0,
                    "usage": {},
                    "response_cache": {
                        "profile": "webarchiver-ai-provider-response-cache-event-v1",
                        "cache_hit": True,
                        "provider_call_skipped": True,
                    },
                }
            },
        )
    ]
    db = _QuotaLedgerDb(rows)
    service = GeneratedScriptRunService()

    result = service.record_ai_call_quota_ledger(db, limit=25)

    assert db.committed is True
    assert len(db.added) == 2
    assert {row.stage for row in db.added} == {"profile", "generation"}
    assert db.added[0].input_tokens == 100
    assert db.added[0].output_tokens == 50
    assert db.added[0].total_tokens == 150
    assert db.added[1].cache_hit is True
    assert db.added[1].provider_call_skipped is True
    assert result["profile"] == "openai-responses-generated-ai-call-quota-ledger-record-v1"
    assert result["candidate_ai_call_count"] == 2
    assert result["inserted_ledger_count"] == 2
    assert result["existing_ledger_count"] == 0
    assert result["input_run_count"] == 1
    dumped = json.dumps(result, sort_keys=True)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped
    assert all(getattr(row, "quota_entry_key", "").startswith("ai-call-quota:") for row in db.added)

    second_db = _QuotaLedgerDb(rows, ledger_rows=db.added)
    second = service.record_ai_call_quota_ledger(second_db, limit=25)
    assert second_db.added == []
    assert second["candidate_ai_call_count"] == 2
    assert second["inserted_ledger_count"] == 0
    assert second["existing_ledger_count"] == 2


def test_enforce_ai_call_token_quota_blocks_projected_recent_window_overage() -> None:
    now = datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc)
    db = _QuotaLedgerDb(
        rows=[],
        ledger_rows=[
            SimpleNamespace(total_tokens=700, created_at=now - timedelta(minutes=10)),
            SimpleNamespace(total_tokens=200, created_at=now - timedelta(hours=2)),
        ],
    )
    service = GeneratedScriptRunService()

    result = service.enforce_ai_call_token_quota(
        db,
        max_tokens=1_000,
        window_seconds=3_600,
        requested_tokens=400,
        now=now,
    )

    assert result["profile"] == "openai-responses-generated-ai-call-token-quota-enforcement-v1"
    assert result["decision"] == "blocked"
    assert result["used_tokens"] == 700
    assert result["requested_tokens"] == 400
    assert result["projected_tokens"] == 1_100
    assert result["over_budget_tokens"] == 100
    dumped = json.dumps(result, sort_keys=True)
    assert "https://example.com" not in dumped
    assert "must-not-copy" not in dumped


def test_enforce_ai_call_token_quota_allows_within_recent_window_budget() -> None:
    now = datetime(2026, 5, 20, 12, 0, tzinfo=timezone.utc)
    db = _QuotaLedgerDb(
        rows=[],
        ledger_rows=[
            SimpleNamespace(total_tokens=300, created_at=now - timedelta(minutes=10)),
        ],
    )
    service = GeneratedScriptRunService()

    result = service.enforce_ai_call_token_quota(
        db,
        max_tokens=1_000,
        window_seconds=3_600,
        requested_tokens=400,
        now=now,
    )

    assert result["decision"] == "allowed"
    assert result["remaining_tokens"] == 300
    assert result["observed_ledger_entry_count"] == 1


def test_record_ai_provider_price_version_writes_compact_idempotent_price_row() -> None:
    db = _PriceVersionDb()
    service = GeneratedScriptRunService()

    result = service.record_ai_provider_price_version(
        db,
        provider="Claude",
        model="claude-sonnet-4",
        price_version="2026-05-25",
        currency="usd",
        input_token_price_per_million=3.0,
        output_token_price_per_million=15.0,
        source="operator",
        effective_from=datetime(2026, 5, 25, tzinfo=timezone.utc),
    )

    assert db.committed is True
    assert len(db.added) == 1
    assert db.added[0].provider == "claude"
    assert db.added[0].currency == "USD"
    assert result["profile"] == "openai-responses-generated-ai-provider-price-version-record-v1"
    assert result["record_status"] == "inserted"
    assert result["price_version"]["price_version_key_hash_prefix"]
    dumped = json.dumps(result, sort_keys=True)
    assert "api-key" not in dumped
    assert "https://example.com" not in dumped

    second_db = _PriceVersionDb(rows=db.added)
    second = service.record_ai_provider_price_version(
        second_db,
        provider="claude",
        model="claude-sonnet-4",
        price_version="2026-05-25",
        currency="USD",
        input_token_price_per_million=3.0,
        output_token_price_per_million=15.0,
        source="operator",
        effective_from=datetime(2026, 5, 25, tzinfo=timezone.utc),
    )
    assert second_db.added == []
    assert second["record_status"] == "existing"


def test_ai_provider_price_table_profile_returns_bounded_authoritative_versions() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            price_version_key=f"price:{index}",
            provider="claude",
            model="claude-sonnet-4",
            price_version=f"2026-05-{25 - index}",
            currency="USD",
            input_token_price_per_million=3.0,
            output_token_price_per_million=15.0,
            effective_from=created_at,
            effective_to=None,
            status="active",
            source="operator",
            created_at=created_at,
        )
        for index in range(3)
    ]
    service = GeneratedScriptRunService()

    result = service.ai_provider_price_table_profile(
        _PriceVersionDb(rows=rows),
        limit=2,
        provider="claude",
        model="claude-sonnet-4",
    )

    assert result["profile"] == "openai-responses-generated-ai-provider-price-table-profile-v1"
    assert result["authoritative_price_table"] is True
    assert result["price_version_count"] == 2
    assert result["price_version_truncated"] is True
    assert result["active_price_version_count"] == 2
    assert result["price_versions"][0]["provider"] == "claude"
    assert "not_provider_billing_reconciliation" in result["limitations"]


def test_record_ai_provider_billing_reconciliation_writes_compact_cost_delta() -> None:
    period_start = datetime(2026, 5, 1, tzinfo=timezone.utc)
    period_end = datetime(2026, 6, 1, tzinfo=timezone.utc)
    price_row = SimpleNamespace(
        price_version_key="price:1",
        provider="claude",
        model="claude-sonnet-4",
        price_version="2026-05",
        currency="USD",
        input_token_price_per_million=3.0,
        output_token_price_per_million=15.0,
        effective_from=period_start,
        effective_to=None,
        status="active",
        source="operator",
        created_at=period_start,
    )
    ledger_rows = [
        SimpleNamespace(
            provider="claude",
            model="claude-sonnet-4",
            input_tokens=1_000_000,
            output_tokens=100_000,
            total_tokens=1_100_000,
            created_at=period_start + timedelta(days=1),
        ),
        SimpleNamespace(
            provider="claude",
            model="unknown-model",
            input_tokens=50,
            output_tokens=10,
            total_tokens=60,
            created_at=period_start + timedelta(days=2),
        ),
        SimpleNamespace(
            provider="claude",
            model="claude-sonnet-4",
            input_tokens=999,
            output_tokens=999,
            total_tokens=1_998,
            created_at=period_end + timedelta(days=1),
        ),
    ]
    db = _BillingReconciliationDb(ledger_rows=ledger_rows, price_rows=[price_row])
    service = GeneratedScriptRunService()

    result = service.record_ai_provider_billing_reconciliation(
        db,
        provider="Claude",
        billing_period_start=period_start,
        billing_period_end=period_end,
        provider_billed_cost=4.5,
        currency="usd",
        source="provider-invoice-summary",
        tolerance_cost=0.01,
    )

    assert db.committed is True
    assert len(db.added) == 1
    row = db.added[0]
    assert row.provider == "claude"
    assert row.provider_billed_cost == 4.5
    assert row.ledger_estimated_cost == 4.5
    assert row.cost_delta == 0.0
    assert row.ledger_entry_count == 2
    assert row.priced_ledger_entry_count == 1
    assert row.missing_price_entry_count == 1
    assert row.reconciliation_status == "missing_price_coverage"
    assert result["profile"] == "openai-responses-generated-ai-provider-billing-reconciliation-record-v1"
    assert result["record_status"] == "inserted"
    assert result["reconciliation"]["input_tokens"] == 1_000_050
    assert result["reconciliation"]["output_tokens"] == 100_010
    dumped = json.dumps(result, sort_keys=True)
    assert "https://example.com" not in dumped
    assert "api-key" not in dumped

    second_db = _BillingReconciliationDb(ledger_rows=ledger_rows, price_rows=[price_row], reconciliation_rows=db.added)
    second = service.record_ai_provider_billing_reconciliation(
        second_db,
        provider="claude",
        billing_period_start=period_start,
        billing_period_end=period_end,
        provider_billed_cost=4.5,
        currency="USD",
        source="provider-invoice-summary",
        tolerance_cost=0.01,
    )
    assert second_db.added == []
    assert second["record_status"] == "existing"


def test_record_ai_budget_approval_writes_compact_idempotent_hash_only_row() -> None:
    period_start = datetime(2026, 5, 1, tzinfo=timezone.utc)
    period_end = datetime(2026, 6, 1, tzinfo=timezone.utc)
    db = _BudgetApprovalDb()
    service = GeneratedScriptRunService()

    result = service.record_ai_budget_approval(
        db,
        budget_scope="GeneratedScripts",
        provider="Claude",
        model="claude-sonnet-4",
        currency="usd",
        budget_period_start=period_start,
        budget_period_end=period_end,
        token_budget=1_000_000,
        cost_budget=50.0,
        approval_status="Approved",
        requested_by="requester@example.com",
        approved_by="approver@example.com",
        source="operator-ticket-123",
    )

    assert db.committed is True
    assert len(db.added) == 1
    row = db.added[0]
    assert row.budget_scope == "generatedscripts"
    assert row.provider == "claude"
    assert row.currency == "USD"
    assert row.token_budget == 1_000_000
    assert row.cost_budget == 50.0
    assert row.requested_by_hash_prefix == hashlib.sha256(b"requester@example.com").hexdigest()[:16]
    assert row.approved_by_hash_prefix == hashlib.sha256(b"approver@example.com").hexdigest()[:16]
    assert result["profile"] == "openai-responses-generated-ai-budget-approval-record-v1"
    assert result["record_status"] == "inserted"
    assert result["approval"]["approval_key_hash_prefix"]
    dumped = json.dumps(result, sort_keys=True)
    assert "requester@example.com" not in dumped
    assert "approver@example.com" not in dumped
    assert "https://example.com" not in dumped
    assert "api-key" not in dumped

    second_db = _BudgetApprovalDb(rows=db.added)
    second = service.record_ai_budget_approval(
        second_db,
        budget_scope="generatedscripts",
        provider="claude",
        model="claude-sonnet-4",
        currency="USD",
        budget_period_start=period_start,
        budget_period_end=period_end,
        token_budget=1_000_000,
        cost_budget=50.0,
        approval_status="approved",
        requested_by="requester@example.com",
        approved_by="approver@example.com",
        source="operator-ticket-123",
    )
    assert second_db.added == []
    assert second["record_status"] == "existing"


def test_ai_budget_approval_profile_returns_bounded_status_counts() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            approval_key=f"approval:{index}",
            budget_scope="generatedscripts",
            provider="claude",
            model="claude-sonnet-4",
            currency="USD",
            budget_period_start=None,
            budget_period_end=None,
            token_budget=1000 + index,
            cost_budget=0.0,
            approval_status="approved" if index < 2 else "pending",
            requested_by_hash_prefix=f"requester{index}",
            approved_by_hash_prefix=f"approver{index}",
            source="operator",
            created_at=created_at - timedelta(minutes=index),
        )
        for index in range(3)
    ]
    service = GeneratedScriptRunService()

    result = service.ai_budget_approval_profile(
        _BudgetApprovalDb(rows=rows),
        limit=2,
        budget_scope="GeneratedScripts",
    )

    assert result["profile"] == "openai-responses-generated-ai-budget-approval-profile-v1"
    assert result["authoritative_budget_approval_ledger"] is True
    assert result["approval_count"] == 2
    assert result["approved_count"] == 2
    assert result["approval_truncated"] is True
    assert result["budget_scope_filter"] == "generatedscripts"
    assert result["approvals"][0]["budget_scope"] == "generatedscripts"
    assert "not_provider_call_gate" in result["limitations"]


def test_enforce_ai_budget_approval_blocks_without_active_approval() -> None:
    service = GeneratedScriptRunService()
    now = datetime(2026, 5, 25, 12, 0, tzinfo=timezone.utc)

    result = service.enforce_ai_budget_approval(
        _BudgetApprovalEnforcementDb(),
        budget_scope="generatedscripts",
        requested_tokens=100,
        now=now,
    )

    assert result["profile"] == "openai-responses-generated-ai-budget-approval-enforcement-v1"
    assert result["decision"] == "blocked"
    assert "missing_active_approved_budget" in result["block_reasons"]
    dumped = json.dumps(result, sort_keys=True)
    assert "requester@example.com" not in dumped
    assert "api-key" not in dumped


def test_enforce_ai_budget_approval_allows_with_active_token_budget_remaining() -> None:
    service = GeneratedScriptRunService()
    now = datetime(2026, 5, 25, 12, 0, tzinfo=timezone.utc)
    approval = SimpleNamespace(
        budget_scope="generatedscripts",
        approval_status="approved",
        provider=None,
        model=None,
        budget_period_start=now - timedelta(hours=1),
        budget_period_end=now + timedelta(hours=1),
        token_budget=1000,
        cost_budget=10.0,
        created_at=now - timedelta(minutes=30),
    )
    ledger_rows = [
        SimpleNamespace(total_tokens=300, created_at=now - timedelta(minutes=10)),
        SimpleNamespace(total_tokens=999, created_at=now - timedelta(days=2)),
    ]

    result = service.enforce_ai_budget_approval(
        _BudgetApprovalEnforcementDb(approval_rows=[approval], ledger_rows=ledger_rows),
        budget_scope="GeneratedScripts",
        requested_tokens=200,
        requested_cost=3.0,
        now=now,
    )

    assert result["decision"] == "allowed"
    assert result["approval_count"] == 1
    assert result["approved_token_budget"] == 1000
    assert result["used_tokens"] == 300
    assert result["projected_tokens"] == 500
    assert result["remaining_tokens"] == 500


def test_enforce_ai_budget_approval_blocks_projected_token_overage() -> None:
    service = GeneratedScriptRunService()
    now = datetime(2026, 5, 25, 12, 0, tzinfo=timezone.utc)
    approval = SimpleNamespace(
        budget_scope="generatedscripts",
        approval_status="approved",
        provider=None,
        model=None,
        budget_period_start=None,
        budget_period_end=None,
        token_budget=400,
        cost_budget=0.0,
        created_at=now - timedelta(minutes=30),
    )
    ledger_rows = [SimpleNamespace(total_tokens=350, created_at=now - timedelta(minutes=10))]

    result = service.enforce_ai_budget_approval(
        _BudgetApprovalEnforcementDb(approval_rows=[approval], ledger_rows=ledger_rows),
        budget_scope="generatedscripts",
        requested_tokens=100,
        now=now,
        lookback_seconds=3600,
    )

    assert result["decision"] == "blocked"
    assert "token_budget_exceeded" in result["block_reasons"]
    assert result["over_budget_tokens"] == 50


def test_generated_ai_quota_budget_and_billing_ledgers_skip_removed_tables_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    service = GeneratedScriptRunService()
    now = datetime(2026, 5, 25, 12, 0, tzinfo=timezone.utc)

    quota_record = service.record_ai_call_quota_ledger(
        db,
        limit=10,
    )
    quota_enforcement = service.enforce_ai_call_token_quota(
        db,
        max_tokens=1_000,
        window_seconds=3_600,
        requested_tokens=100,
        now=now,
    )
    budget_enforcement = service.enforce_ai_budget_approval(
        db,
        budget_scope="GeneratedScripts",
        requested_tokens=100,
        requested_cost=1.25,
        now=now,
    )
    price_record = service.record_ai_provider_price_version(
        db,
        provider="Claude",
        model="claude-sonnet-4",
        price_version="2026-05-25",
        input_token_price_per_million=3.0,
        output_token_price_per_million=15.0,
        effective_from=now,
    )
    price_profile = service.ai_provider_price_table_profile(db, limit=5, provider="Claude")
    billing_record = service.record_ai_provider_billing_reconciliation(
        db,
        provider="Claude",
        billing_period_start=now - timedelta(days=30),
        billing_period_end=now,
        provider_billed_cost=10.0,
    )
    approval_record = service.record_ai_budget_approval(
        db,
        budget_scope="GeneratedScripts",
        token_budget=1_000,
        provider="Claude",
        budget_period_start=now - timedelta(days=1),
        budget_period_end=now + timedelta(days=1),
    )
    approval_profile = service.ai_budget_approval_profile(db, limit=5, budget_scope="GeneratedScripts")

    assert quota_record["record_status"] == "not_persisted_removed_ledger"
    assert quota_record["removed_table"] == "generated_ai_call_quota_ledgers"
    assert quota_record["removed_ledger_table_query"] is False
    assert quota_enforcement["decision"] == "blocked"
    assert quota_enforcement["removed_table"] == "generated_ai_call_quota_ledgers"
    assert quota_enforcement["removed_ledger_table_query"] is False
    assert "removed_quota_ledger_unavailable" in quota_enforcement["block_reasons"]
    assert budget_enforcement["decision"] == "blocked"
    assert budget_enforcement["removed_tables"] == [
        "generated_ai_budget_approvals",
        "generated_ai_call_quota_ledgers",
    ]
    assert budget_enforcement["removed_ledger_table_query"] is False
    assert "removed_budget_approval_ledger_unavailable" in budget_enforcement["block_reasons"]
    assert price_record["record_status"] == "not_persisted_removed_ledger"
    assert price_record["removed_table"] == "generated_ai_provider_price_versions"
    assert price_record["removed_ledger_table_query"] is False
    assert price_profile["ledger_status"] == "skipped_removed_ledger"
    assert price_profile["removed_ledger_table_query"] is False
    assert price_profile["authoritative_price_table"] is False
    assert billing_record["record_status"] == "not_persisted_removed_ledger"
    assert billing_record["removed_tables"] == [
        "generated_ai_provider_billing_reconciliations",
        "generated_ai_call_quota_ledgers",
        "generated_ai_provider_price_versions",
    ]
    assert billing_record["removed_ledger_table_query"] is False
    assert approval_record["record_status"] == "not_persisted_removed_ledger"
    assert approval_record["removed_table"] == "generated_ai_budget_approvals"
    assert approval_record["removed_ledger_table_query"] is False
    assert approval_profile["ledger_status"] == "skipped_removed_ledger"
    assert approval_profile["removed_ledger_table_query"] is False
    assert approval_profile["authoritative_budget_approval_ledger"] is False


def test_ai_call_usage_scorecard_bounds_prompt_key_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=600 + index,
            script_id=40 + index,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            sample_summaries_json=[],
            profile_json={},
            generation_json={
                "stage": "generate",
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": "gpt-5.5",
                    "prompt_key": f"webarchiver.prompt_{index:02d}",
                    "attempt_count": 1,
                    "duration_ms": 100,
                    "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                },
            },
            evaluation_json={},
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.ai_call_usage_scorecard(db, limit=25)

    assert result["prompt_key_profile_limit"] == 10
    assert result["prompt_key_profile_count"] == 10
    assert result["prompt_key_profile_total_count"] == 12
    assert result["prompt_key_profile_truncated"] is True
    assert result["prompt_key_profiles"] == [
        {"prompt_key": f"webarchiver.prompt_{index:02d}", "call_count": 1, "total_tokens": 15}
        for index in range(10)
    ]


def test_ai_call_usage_scorecard_bounds_stage_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=650,
            script_id=45,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            sample_summaries_json=[
                {
                    "ai_call": {
                        "profile": "openai-responses-ai-call-usage-v1",
                        "model": "gpt-5.5",
                        "prompt_key": "webarchiver.page_summary",
                        "attempt_count": 1,
                        "duration_ms": 100,
                        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                    }
                }
            ],
            profile_json={},
            generation_json={},
            evaluation_json={},
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.ai_call_usage_scorecard(db, limit=25)

    assert result["stage_profile_limit"] == 10
    assert result["stage_profile_count"] == 1
    assert result["stage_profile_total_count"] == 1
    assert result["stage_profile_truncated"] is False
    assert result["stage_profiles"] == [
        {"stage": "sample_summary", "call_count": 1, "total_tokens": 15},
    ]


def test_ai_call_usage_scorecard_bounds_model_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=700 + index,
            script_id=50 + index,
            provider="claude",
            pipeline_stage="generate",
            status="generated",
            model=f"gpt-test-{index:02d}",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            sample_summaries_json=[],
            profile_json={},
            generation_json={
                "stage": "generate",
                "ai_call": {
                    "profile": "openai-responses-ai-call-usage-v1",
                    "model": f"gpt-test-{index:02d}",
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "attempt_count": 1,
                    "duration_ms": 100,
                    "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
                },
            },
            evaluation_json={},
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.ai_call_usage_scorecard(db, limit=25)

    assert result["model_profile_limit"] == 10
    assert result["model_profile_count"] == 10
    assert result["model_profile_total_count"] == 12
    assert result["model_profile_truncated"] is True
    assert result["model_profiles"] == [
        {"model": f"gpt-test-{index:02d}", "call_count": 1, "total_tokens": 15}
        for index in range(10)
    ]


def test_ai_call_usage_scorecard_marks_top_token_calls_truncated() -> None:
    sample_summaries = [
        {
            "ai_call": {
                "profile": "openai-responses-ai-call-usage-v1",
                "model": "gpt-5.5",
                "prompt_key": f"webarchiver.page_summary.{index}",
                "attempt_count": 1,
                "duration_ms": 10 + index,
                "usage": {"input_tokens": 100 + index, "output_tokens": 0, "total_tokens": 100 + index},
                "raw_completion": "must-not-copy",
            }
        }
        for index in range(12)
    ]
    rows = [
        SimpleNamespace(
            id=601,
            sample_summaries_json=sample_summaries,
            profile_json={},
            generation_json={},
            samples_json=[{"url": "https://example.com/secret"}],
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.ai_call_usage_scorecard(db, limit=25)

    assert result["ai_call_count"] == 12
    assert result["top_token_call_limit"] == 10
    assert result["top_token_call_count"] == 10
    assert result["top_token_call_truncated"] is True
    assert [item["total_tokens"] for item in result["top_token_call_profiles"]] == [111, 110, 109, 108, 107, 106, 105, 104, 103, 102]
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://example.com/secret" not in dumped


def test_generated_repair_plan_prioritizes_compact_reask_batches_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=211,
            script_id=12,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://example.com/private/article",
                        "success": True,
                        "raw_validation_payload": "must-not-copy",
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {
                                    "metric": "max_template_noise_ratio",
                                    "expected": 0.25,
                                    "actual": 0.74,
                                    "passed": False,
                                },
                                {
                                    "metric": "require_probably_readable",
                                    "expected": True,
                                    "actual": False,
                                    "passed": False,
                                },
                            ],
                            "schema_field_expectations": [
                                {
                                    "field": "author",
                                    "passed": False,
                                    "actual": "must-not-copy",
                                    "confidence_passed": False,
                                    "provenance_passed": False,
                                }
                            ],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=212,
            script_id=12,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://example.com/private/second",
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
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.generated_repair_plan(db, limit=25)

    assert result == {
        "profile": "guardrails-instructor-inspired-generated-repair-plan-v1",
        "source": "generated_script_runs.validation_and_runtime_summaries",
        "input_run_limit": 25,
        "input_run_count": 2,
        "input_run_truncated": False,
        "reask_candidate_count": 2,
        "plan_status": "ready",
        "prompt_context_policy": {
            "include_compact_profiles": True,
            "include_raw_validation_payload": False,
            "include_raw_urls": False,
            "include_raw_field_values": False,
            "include_raw_prompt_or_completion": False,
        },
        "repair_batch_limit": 10,
        "repair_batch_count": 7,
        "repair_batch_total_count": 7,
        "repair_batch_truncated": False,
        "repair_batches": [
            {
                "batch_type": "quality_metric",
                "name": "max_template_noise_ratio",
                "run_count": 2,
                "priority": 1,
                "instruction_kind": "tighten_content_selection",
            },
            {
                "batch_type": "quality_metric",
                "name": "require_probably_readable",
                "run_count": 1,
                "priority": 2,
                "instruction_kind": "improve_readable_content_extraction",
            },
            {
                "batch_type": "save_policy",
                "name": "reduce_template_noise",
                "run_count": 2,
                "priority": 3,
                "instruction_kind": "tighten_save_policy_template_noise",
            },
            {
                "batch_type": "save_policy",
                "name": "preserve_reader_main_content",
                "run_count": 1,
                "priority": 4,
                "instruction_kind": "improve_save_policy_content_selection",
            },
            {
                "batch_type": "schema_field",
                "name": "author",
                "run_count": 1,
                "priority": 5,
                "instruction_kind": "repair_field_extraction",
            },
            {
                "batch_type": "repair_target",
                "name": "readable_text_extraction.readability_signal.template_noise_ratio",
                "run_count": 2,
                "priority": 6,
                "instruction_kind": "repair_target",
            },
            {
                "batch_type": "repair_target",
                "name": "readable_text_extraction.readability_signal.is_probably_readable",
                "run_count": 1,
                "priority": 7,
                "instruction_kind": "repair_target",
            },
        ],
        "limitations": [
            "compact_plan_only",
            "recent_runs_only",
            "not_raw_validation_store",
            "not_prompt_retry",
            "not_auto_runtime_repair_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "raw_text_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://example.com" not in dumped


def test_generated_repair_plan_bounds_repair_batches() -> None:
    rows = [
        SimpleNamespace(
            id=220,
            script_id=12,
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
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.generated_repair_plan(db, limit=25)

    assert result["repair_batch_limit"] == 10
    assert result["repair_batch_count"] == 10
    assert result["repair_batch_total_count"] == 20
    assert result["repair_batch_truncated"] is True
    assert result["repair_batches"] == [
        {
            "batch_type": "quality_metric",
            "name": f"metric_{index:02d}",
            "run_count": 1,
            "priority": index + 1,
            "instruction_kind": "repair_quality_metric",
        }
        for index in range(10)
    ]


def test_generated_repair_plan_batches_runtime_failures_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=213,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="trial_failed",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://secret.example/private/article",
                        "success": False,
                        "error_kind": "TimeoutError",
                        "error": "must-not-copy",
                    }
                ],
            },
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.generated_repair_plan(db, limit=25)

    assert result["plan_status"] == "ready"
    assert result["repair_batches"] == [
        {
            "batch_type": "runtime_failure",
            "name": "TimeoutError",
            "run_count": 1,
            "priority": 1,
            "instruction_kind": "stabilize_runtime_timeout",
        }
    ]
    dumped = json.dumps(result)
    assert "must-not-copy" not in dumped
    assert "https://secret.example" not in dumped


def test_generated_repair_plan_normalizes_raw_like_runtime_error_kinds_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=214,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="trial_failed",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://secret.example/private/article",
                        "success": False,
                        "error_kind": "https://secret.example/private/article RuntimeError stack must-not-copy",
                        "error": "must-not-copy",
                    }
                ],
            },
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.generated_repair_plan(db, limit=25)

    assert result["repair_batches"] == [
        {
            "batch_type": "runtime_failure",
            "name": "runtime_error",
            "run_count": 1,
            "priority": 1,
            "instruction_kind": "repair_runtime_execution",
        }
    ]
    dumped = json.dumps(result)
    assert "https://secret.example" not in dumped
    assert "must-not-copy" not in dumped


def test_generated_repair_plan_batches_near_duplicate_storage_pressure_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=216,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://example.com/private/article-1",
                        "success": True,
                        "result": {
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-a"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                            "saved_records": [{"title": "Raw title must not be copied"}],
                        },
                    },
                    {
                        "url": "https://example.com/private/article-2",
                        "success": True,
                        "result": {
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.11,
                                "useful_text_signature": {"digest": "digest-b"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                            },
                            "saved_records": [{"title": "Second raw title must not be copied"}],
                        },
                    },
                ],
            },
            created_at=None,
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.generated_repair_plan(db, limit=25)

    assert result["plan_status"] == "ready"
    assert result["reask_candidate_count"] == 1
    assert result["repair_batches"] == [
        {
            "batch_type": "storage_policy",
            "name": "near_duplicate_storage_skip_pressure",
            "run_count": 1,
            "priority": 1,
            "instruction_kind": "tighten_near_duplicate_storage_skip_policy",
        }
    ]
    assert "not_storage_skip_decision" in result["limitations"]
    assert "not_payload_delete_decision" in result["limitations"]
    assert "raw_text_not_returned" in result["limitations"]
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Raw title" not in dumped


def test_generated_repair_plan_batches_selector_drift_without_raw_payloads() -> None:
    rows = [
        _run_with_generation(
            {
                "stage": "generate",
                "template_hints": {
                    "generated_spec_selector_artifacts": [
                        {
                            "field": "title",
                            "primary_selector": "h1.private-title",
                            "fallback_selectors": [".private-title"],
                            "selector_fingerprint": "fp-title",
                        }
                    ]
                },
            }
        )
    ]
    rows[0].id = 217
    rows[0].evaluation_json = {
        "stage": "evaluate",
        "trial_results": [
            {
                "url": "https://example.com/private/article",
                "success": True,
                "result": {
                    "selector_relocation_evidence": [
                        {
                            "field": "title",
                            "decision": "needs_review",
                            "best_similarity": 0.62,
                            "candidate_count": 3,
                            "text": "Raw relocated title must not be copied",
                            "url": "https://example.com/private/article",
                        }
                    ]
                },
            }
        ],
    }
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.generated_repair_plan(db, limit=25)

    assert result["plan_status"] == "ready"
    assert result["reask_candidate_count"] == 1
    assert result["repair_batches"] == [
        {
            "batch_type": "selector_drift",
            "name": "title",
            "run_count": 1,
            "priority": 1,
            "instruction_kind": "repair_selector_artifact",
        }
    ]
    assert "raw_selectors_not_returned" in result["limitations"]
    assert "raw_dom_not_returned" in result["limitations"]
    dumped = json.dumps(result)
    assert "h1.private-title" not in dumped
    assert "https://example.com/private/article" not in dumped
    assert "Raw relocated title" not in dumped


def test_generated_repair_plan_counts_distinct_selector_and_validation_reask_candidates() -> None:
    validation_row = SimpleNamespace(
        id=218,
        script_id=12,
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
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/private/content",
                    "success": True,
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {
                                "metric": "max_template_noise_ratio",
                                "expected": 0.25,
                                "actual": 0.74,
                                "passed": False,
                            }
                        ]
                    },
                }
            ],
        },
        created_at=None,
    )
    selector_row = _run_with_generation(
        {
            "stage": "generate",
            "template_hints": {
                "generated_spec_selector_artifacts": [
                    {
                        "field": "headline",
                        "primary_selector": "h1.private-headline",
                        "selector_fingerprint": "fp-headline",
                    }
                ]
            },
        }
    )
    selector_row.id = 219
    selector_row.evaluation_json = {
        "stage": "evaluate",
        "trial_results": [
            {
                "result": {
                    "selector_relocation_evidence": [
                        {
                            "field": "headline",
                            "decision": "rejected",
                            "best_similarity": 0.41,
                            "candidate_count": 2,
                        }
                    ]
                }
            }
        ],
    }
    rows = [validation_row, selector_row]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.generated_repair_plan(db, limit=25)

    assert result["reask_candidate_count"] == 2
    assert [batch["batch_type"] for batch in result["repair_batches"]] == [
        "quality_metric",
        "save_policy",
        "selector_drift",
        "repair_target",
    ]


def test_saved_information_scorecard_aggregates_recent_run_saved_information_summaries() -> None:
    rows = [
        SimpleNamespace(
            id=101,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                            "saved_records": [{"title": "Useful", "url": "https://example.com/article/1"}],
                            "record_identity": {"key_fields": ["url"], "record_type": "article"},
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.12,
                                "useful_text_signature": {"digest": "digest-a"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {
                                    "metric": "max_template_noise_ratio",
                                    "expected": 0.25,
                                    "actual": 0.61,
                                    "passed": False,
                                }
                            ],
                            "schema_field_expectations": [
                                {"field": "author", "passed": False, "provenance_passed": False}
                            ],
                        },
                    },
                    {
                        "url": "https://example.com/article/2",
                        "success": True,
                        "result": {
                            "structured_fields": {"title": "Second", "author": "Ada"},
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.4,
                                "useful_text_signature": {"digest": "digest-a"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                            },
                        },
                    },
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=102,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="trial_failed",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://example.com/article/3",
                        "success": False,
                        "result": {
                            "fields": {"title": "Only title"},
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.8,
                            },
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=103,
            script_id=12,
            provider="claude",
            pipeline_stage="profile",
            status="profiled",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status=None,
            acceptance_reason=None,
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.saved_information_scorecard(db, limit=25)

    assert result == {
        "profile": "unstructured-inspired-generated-saved-information-profile-v1",
        "source": "generated_script_runs.saved_information_summary",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "unprofiled_run_count": 1,
        "trial_count": 3,
        "successful_trial_count": 2,
        "result_with_structured_fields_count": 2,
        "saved_record_count": 1,
        "structured_field_count": 3,
        "readability_signal_count": 3,
        "probably_readable_count": 2,
        "low_noise_readable_count": 1,
        "useful_text_digest_count": 2,
        "unique_useful_text_digest_count": 1,
        "near_duplicate_fingerprint_count": 2,
        "near_duplicate_storage_skip_advisory_run_count": 1,
        "near_duplicate_storage_skip_candidate_count": 1,
        "near_duplicate_storage_skip_cluster_count": 1,
        "record_identity_profiled_run_count": 2,
        "record_identity_digest_count": 3,
        "saved_information_hit_rate": 1.0,
        "low_noise_readable_rate": 0.33,
        "field_profile_limit": 10,
        "field_profile_count": 2,
        "field_profile_total_count": 2,
        "field_profile_truncated": False,
        "field_profiles": [{"field": "author", "run_count": 1}, {"field": "title", "run_count": 2}],
        "failed_quality_metric_profile_limit": 10,
        "failed_quality_metric_profile_count": 1,
        "failed_quality_metric_profile_total_count": 1,
        "failed_quality_metric_profile_truncated": False,
        "failed_quality_metric_profiles": [{"metric": "max_template_noise_ratio", "run_count": 1}],
        "failed_schema_field_profile_limit": 10,
        "failed_schema_field_profile_count": 1,
        "failed_schema_field_profile_total_count": 1,
        "failed_schema_field_profile_truncated": False,
        "failed_schema_field_profiles": [{"field": "author", "run_count": 1}],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_text_store",
            "not_element_store",
            "not_entity_resolution",
            "not_auto_script_promotion",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Useful" not in dumped
    assert "Second" not in dumped
    assert "Only title" not in dumped


def test_generated_crawler_usefulness_pressure_profile_ranks_compact_repair_signals() -> None:
    rows = [
        SimpleNamespace(
            id=201,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                            "structured_fields": {
                                "title": "Template headline",
                                "author": "Private Author",
                            },
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.81,
                                "useful_text_signature": {"digest": "digest-template"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {
                                    "metric": "max_template_noise_ratio",
                                    "expected": 0.25,
                                    "actual": 0.81,
                                    "passed": False,
                                }
                            ],
                            "schema_field_expectations": [
                                {
                                    "field": "author",
                                    "passed": False,
                                    "provenance_passed": False,
                                    "confidence_passed": False,
                                }
                            ],
                        },
                    },
                    {
                        "url": "https://example.com/article/2",
                        "success": True,
                        "result": {
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.9,
                                "useful_text_signature": {"digest": "digest-template"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                        },
                    },
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=202,
            script_id=13,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://example.com/product/1",
                        "success": True,
                        "result": {
                            "saved_records": [
                                {
                                    "title": "Useful product",
                                    "url": "https://example.com/product/1",
                                }
                            ],
                            "record_identity": {
                                "key_fields": ["url"],
                                "record_type": "product",
                            },
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-product"},
                            },
                        },
                    }
                ],
            },
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.usefulness_pressure_profile(db, limit=25)

    assert result == {
        "profile": "langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1",
        "source": "generated_script_runs.saved_information_summary_and_validation_evidence",
        "input_run_limit": 25,
        "input_run_count": 2,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "unprofiled_run_count": 0,
        "pressure_run_count": 1,
        "pressure_signal_counts": {
            "field_grounding_gap": 1,
            "low_useful_text_diversity": 1,
            "near_duplicate_pressure": 1,
            "saved_information_gap": 1,
            "template_noise_pressure": 1,
        },
        "recommended_action_counts": {
            "add_or_repair_field_grounding": 1,
            "monitor": 1,
        },
        "run_profile_limit": 10,
        "run_profile_count": 2,
        "run_profile_total_count": 2,
        "run_profile_truncated": False,
        "run_profiles": [
            {
                "run_id": 201,
                "script_id": 12,
                "acceptance_status": "needs_review",
                "pressure_score": 7.5,
                "pressure_signals": [
                    "field_grounding_gap",
                    "template_noise_pressure",
                    "saved_information_gap",
                    "near_duplicate_pressure",
                    "low_useful_text_diversity",
                ],
                "recommended_action": "add_or_repair_field_grounding",
                "trial_count": 2,
                "saved_information_hit_rate": 0.5,
                "low_noise_readable_rate": 0.0,
                "template_noise_ratio_max": 0.9,
                "useful_text_digest_count": 2,
                "unique_useful_text_digest_count": 1,
                "useful_text_uniqueness_rate": 0.5,
                "near_duplicate_candidate_count": 1,
                "near_duplicate_cluster_count": 1,
                "failed_quality_metric_count": 1,
                "failed_schema_field_count": 1,
                "provenance_failure_count": 1,
                "confidence_failure_count": 1,
            },
            {
                "run_id": 202,
                "script_id": 13,
                "acceptance_status": "accepted",
                "pressure_score": 0,
                "pressure_signals": [],
                "recommended_action": "monitor",
                "trial_count": 1,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 1.0,
                "template_noise_ratio_max": 0.1,
                "useful_text_digest_count": 1,
                "unique_useful_text_digest_count": 1,
                "useful_text_uniqueness_rate": 1.0,
                "near_duplicate_candidate_count": 0,
                "near_duplicate_cluster_count": 0,
                "failed_quality_metric_count": 0,
                "failed_schema_field_count": 0,
                "provenance_failure_count": 0,
                "confidence_failure_count": 0,
            },
        ],
        "usefulness_policy": {
            "grounding_reference": "langextract_source_grounded_extractions",
            "low_noise_template_noise_ratio_max": 0.25,
            "minimum_saved_information_hit_rate": 0.8,
            "minimum_low_noise_readable_rate": 0.5,
            "minimum_useful_text_uniqueness_rate": 0.75,
            "raw_text_persisted": False,
            "raw_field_values_returned": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_run_profiles",
            "not_raw_text_store",
            "not_source_span_store",
            "not_storage_skip_decision",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Template headline" not in dumped
    assert "Useful product" not in dumped
    assert "Private Author" not in dumped


def test_generated_crawler_content_near_duplicate_signature_profile_reports_readiness_without_raw_text() -> None:
    rows = [
        SimpleNamespace(
            id=301,
            script_id=21,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                            "saved_records": [{"title": "Useful article", "body": "raw text must stay hidden"}],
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
                            "structured_fields": {"title": "Second useful article"},
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-b"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                            },
                        },
                    },
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=302,
            script_id=22,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://example.com/template/1",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Template duplicate"}],
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.91,
                                "useful_text_signature": {"digest": "digest-template"},
                                "near_duplicate_signature": {"fingerprint_hex": "aa00"},
                            },
                        },
                    },
                    {
                        "url": "https://example.com/template/2",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Template duplicate again"}],
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.95,
                                "useful_text_signature": {"digest": "digest-template"},
                                "near_duplicate_signature": {"fingerprint_hex": "aa01"},
                            },
                        },
                    },
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=303,
            script_id=23,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="trial_failed",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://example.com/empty/1",
                        "success": True,
                        "result": {"structured_fields": {"title": "No signature"}},
                    }
                ],
            },
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.content_near_duplicate_signature_profile(db, limit=25)

    assert result == {
        "profile": "datasketch-inspired-generated-content-near-duplicate-signature-profile-v1",
        "source": "generated_script_runs.saved_information_summary_near_duplicate_evidence",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_run_count": 3,
        "unprofiled_run_count": 0,
        "signature_ready_run_count": 1,
        "useful_text_digest_count": 4,
        "unique_useful_text_digest_count": 3,
        "useful_text_uniqueness_rate": 0.75,
        "near_duplicate_candidate_count": 2,
        "near_duplicate_cluster_count": 2,
        "signature_readiness_counts": {
            "missing_useful_text_digest": 1,
            "signature_index_ready": 1,
            "template_noise_pressure": 1,
        },
        "run_profile_limit": 10,
        "run_profile_count": 3,
        "run_profile_total_count": 3,
        "run_profile_truncated": False,
        "run_profiles": [
            {
                "run_id": 302,
                "script_id": 22,
                "acceptance_status": "needs_review",
                "signature_readiness_status": "template_noise_pressure",
                "signature_pressure_score": 1.75,
                "useful_text_digest_count": 2,
                "unique_useful_text_digest_count": 1,
                "useful_text_uniqueness_rate": 0.5,
                "readability_signal_count": 2,
                "low_noise_readable_rate": 0.0,
                "saved_information_hit_rate": 1.0,
                "near_duplicate_fingerprint_count": 2,
                "near_duplicate_candidate_count": 1,
                "near_duplicate_cluster_count": 1,
                "recommended_index_action": "tighten_save_policy_template_noise",
            },
            {
                "run_id": 301,
                "script_id": 21,
                "acceptance_status": "accepted",
                "signature_readiness_status": "signature_index_ready",
                "signature_pressure_score": 1.5,
                "useful_text_digest_count": 2,
                "unique_useful_text_digest_count": 2,
                "useful_text_uniqueness_rate": 1.0,
                "readability_signal_count": 2,
                "low_noise_readable_rate": 1.0,
                "saved_information_hit_rate": 1.0,
                "near_duplicate_fingerprint_count": 2,
                "near_duplicate_candidate_count": 1,
                "near_duplicate_cluster_count": 1,
                "recommended_index_action": "prepare_manual_lsh_storage_skip_review",
            },
            {
                "run_id": 303,
                "script_id": 23,
                "acceptance_status": "needs_review",
                "signature_readiness_status": "missing_useful_text_digest",
                "signature_pressure_score": 0.75,
                "useful_text_digest_count": 0,
                "unique_useful_text_digest_count": 0,
                "useful_text_uniqueness_rate": 0.0,
                "readability_signal_count": 0,
                "low_noise_readable_rate": 0.0,
                "saved_information_hit_rate": 1.0,
                "near_duplicate_fingerprint_count": 0,
                "near_duplicate_candidate_count": 0,
                "near_duplicate_cluster_count": 0,
                "recommended_index_action": "collect_signature_evidence",
            },
        ],
        "signature_index_policy": {
            "reference": "datasketch_minhash_lsh_saved_useful_text_signatures",
            "signature_source": "saved_information_summary.useful_text_digest_and_readability_signal",
            "minimum_saved_information_hit_rate": 0.8,
            "minimum_low_noise_readable_rate": 0.5,
            "minimum_useful_text_digest_count": 1,
            "lsh_candidate_generation_only": True,
            "storage_skip_requires_manual_strategy": True,
            "raw_text_persisted": False,
            "raw_field_values_returned": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_run_profiles",
            "not_runtime_minhash_index",
            "not_runtime_lsh_query",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Useful article" not in dumped
    assert "Second useful article" not in dumped
    assert "raw text must stay hidden" not in dumped


def test_generated_crawler_content_near_duplicate_index_feed_readiness_profile_bridges_signature_evidence_without_raw_text() -> None:
    rows = [
        SimpleNamespace(
            id=301,
            script_id=21,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                            "saved_records": [{"title": "Useful article", "body": "raw text must stay hidden"}],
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
                            "structured_fields": {"title": "Second useful article"},
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-b"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                            },
                        },
                    },
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=302,
            script_id=22,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://example.com/template/1",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Template duplicate"}],
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.91,
                                "useful_text_signature": {"digest": "digest-template"},
                                "near_duplicate_signature": {"fingerprint_hex": "aa00"},
                            },
                        },
                    },
                    {
                        "url": "https://example.com/template/2",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Template duplicate again"}],
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.95,
                                "useful_text_signature": {"digest": "digest-template"},
                                "near_duplicate_signature": {"fingerprint_hex": "aa01"},
                            },
                        },
                    },
                ],
            },
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.content_near_duplicate_index_feed_readiness_profile(db, limit=25)

    assert result == {
        "profile": "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1",
        "source": "generated_script_runs.saved_information_summary_for_near_duplicate_index_feed",
        "input_run_limit": 25,
        "input_run_count": 2,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "unprofiled_run_count": 0,
        "index_feed_ready_run_count": 1,
        "signature_row_candidate_count": 3,
        "lsh_bucket_entry_candidate_count": 96,
        "manual_review_candidate_count": 2,
        "index_feed_readiness": {
            "index_feed_status": "index_feed_ready",
            "blockers": [],
            "readiness_counts": {"index_feed_ready": 1, "template_noise_pressure": 1},
            "recommended_action_counts": {
                "prepare_candidate_pair_review_feed": 1,
                "tighten_save_policy_template_noise": 1,
            },
            "partition_counts": {"script-0021/window=recent": 1, "script-0022/window=recent": 1},
        },
        "feed_row_profile_limit": 10,
        "feed_row_profile_count": 2,
        "feed_row_profile_total_count": 2,
        "feed_row_profile_truncated": False,
        "feed_row_profiles": [
            {
                "profile": "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-row-v1",
                "run_id": 302,
                "script_id": 22,
                "acceptance_status": "needs_review",
                "index_feed_readiness_status": "template_noise_pressure",
                "partition_key": "script-0022/window=recent",
                "signature_row_candidate_count": 1,
                "lsh_bucket_entry_candidate_count": 32,
                "candidate_pair_review_count": 1,
                "near_duplicate_cluster_count": 1,
                "useful_text_digest_count": 2,
                "unique_useful_text_digest_count": 1,
                "useful_text_uniqueness_rate": 0.5,
                "readability_signal_count": 2,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 0.0,
                "recommended_index_feed_action": "tighten_save_policy_template_noise",
                "raw_url_persisted": False,
                "raw_text_persisted": False,
                "raw_field_value_persisted": False,
                "raw_script_source_persisted": False,
            },
            {
                "profile": "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-row-v1",
                "run_id": 301,
                "script_id": 21,
                "acceptance_status": "accepted",
                "index_feed_readiness_status": "index_feed_ready",
                "partition_key": "script-0021/window=recent",
                "signature_row_candidate_count": 2,
                "lsh_bucket_entry_candidate_count": 64,
                "candidate_pair_review_count": 1,
                "near_duplicate_cluster_count": 1,
                "useful_text_digest_count": 2,
                "unique_useful_text_digest_count": 2,
                "useful_text_uniqueness_rate": 1.0,
                "readability_signal_count": 2,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 1.0,
                "recommended_index_feed_action": "prepare_candidate_pair_review_feed",
                "raw_url_persisted": False,
                "raw_text_persisted": False,
                "raw_field_value_persisted": False,
                "raw_script_source_persisted": False,
            },
        ],
        "index_feed_contract": {
            "source_profile": "datasketch-inspired-generated-content-near-duplicate-signature-profile-v1",
            "target_index_plan": "datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1",
            "signature_source": "saved_information_summary.useful_text_digest_and_readability_signal",
            "partition_key": "script_id_mod_1024_plus_recent_signature_window",
            "lsh_band_count_assumption": 32,
            "candidate_generation_only": True,
            "storage_skip_requires_manual_strategy": True,
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
            "raw_script_source_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_feed_row_profiles",
            "not_runtime_minhash_index",
            "not_runtime_lsh_query",
            "not_index_writer",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Useful article" not in dumped
    assert "Second useful article" not in dumped
    assert "Template duplicate" not in dumped
    assert "raw text must stay hidden" not in dumped


def test_structured_metadata_scorecard_aggregates_extruct_style_metadata_without_raw_values() -> None:
    rows = [
        SimpleNamespace(
            id=201,
            script_id=12,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="structured_metadata_review",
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
                            "structured_metadata": {
                                "json_ld": [
                                    {
                                        "@type": "https://schema.org/Article",
                                        "headline": "Private headline",
                                        "url": "https://example.com/article/1",
                                    }
                                ],
                                "opengraph": {
                                    "properties": [
                                        ["og:title", "Private headline"],
                                        ["og:type", "article"],
                                        ["og:url", "https://example.com/article/1"],
                                    ],
                                },
                            }
                        },
                    },
                    {
                        "url": "https://example.com/article/2",
                        "success": True,
                        "result": {
                            "structured_metadata": {
                                "microdata": [
                                    {
                                        "itemtype": "https://schema.org/Event",
                                        "name": "Private event",
                                    }
                                ],
                                "rdfa": [],
                            }
                        },
                    },
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=202,
            script_id=13,
            provider="claude",
            pipeline_stage="profile",
            status="profiled",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status=None,
            acceptance_reason=None,
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.structured_metadata_scorecard(db, limit=25)

    assert result == {
        "profile": "extruct-inspired-generated-structured-metadata-profile-v1",
        "source": "generated_script_runs.structured_metadata_summary",
        "input_run_limit": 25,
        "input_run_count": 2,
        "input_run_truncated": False,
        "profiled_run_count": 1,
        "unprofiled_run_count": 1,
        "trial_count": 2,
        "successful_trial_count": 2,
        "result_with_structured_metadata_count": 2,
        "structured_metadata_item_count": 3,
        "structured_metadata_hit_rate": 1.0,
        "vocabulary_counts": {"json_ld": 1, "microdata": 1, "opengraph": 1},
        "type_profile_limit": 10,
        "type_profile_count": 2,
        "type_profile_total_count": 2,
        "type_profile_truncated": False,
        "type_profiles": [
            {"type": "article", "run_count": 2},
            {"type": "event", "run_count": 1},
        ],
        "field_profile_limit": 10,
        "field_profile_count": 8,
        "field_profile_total_count": 8,
        "field_profile_truncated": False,
        "field_profiles": [
            {"field": "headline", "run_count": 1},
            {"field": "itemtype", "run_count": 1},
            {"field": "name", "run_count": 1},
            {"field": "og_title", "run_count": 1},
            {"field": "og_type", "run_count": 1},
            {"field": "og_url", "run_count": 1},
            {"field": "type", "run_count": 1},
            {"field": "url", "run_count": 1},
        ],
        "structured_metadata_policy": {
            "reference": "extruct_json_ld_microdata_rdfa_opengraph_microformats_dublin_core",
            "saved_information_use": "prefer_embedded_structured_facts_as_compact_extraction_evidence",
            "raw_metadata_values_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_metadata_store",
            "not_raw_metadata_values",
            "not_entity_resolution",
            "not_schema_org_validation",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Private headline" not in dumped
    assert "Private event" not in dumped


def test_quality_improvement_profile_tracks_per_script_trend_without_raw_payloads() -> None:
    older_run = SimpleNamespace(
        id=101,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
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
                    "url": "https://example.com/old-article",
                    "success": True,
                    "result": {
                        "fields": {"title": "Old template title"},
                        "readability_signal": {
                            "is_probably_readable": False,
                            "template_noise_ratio": 0.8,
                        },
                    },
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {"metric": "max_template_noise_ratio", "actual": 0.8, "passed": False}
                        ]
                    },
                },
                {"url": "https://example.com/old-failure", "success": False, "error_kind": "TimeoutError"},
            ],
        },
        created_at=None,
    )
    newer_run = SimpleNamespace(
        id=104,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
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
                    "url": "https://example.com/new-article",
                    "success": True,
                    "result": {
                        "saved_records": [{"title": "Useful story", "url": "https://example.com/new-article"}],
                        "record_identity": {"key_fields": ["url"], "record_type": "article"},
                        "readability_signal": {
                            "is_probably_readable": True,
                            "template_noise_ratio": 0.1,
                            "useful_text_signature": {"digest": "digest-new"},
                        },
                    },
                },
                {
                    "url": "https://example.com/new-article-2",
                    "success": True,
                    "result": {
                        "structured_fields": {"title": "Second useful story", "author": "Ada"},
                        "readability_signal": {
                            "is_probably_readable": True,
                            "template_noise_ratio": 0.15,
                            "useful_text_signature": {"digest": "digest-second"},
                        },
                    },
                },
            ],
        },
        created_at=None,
    )
    other_script_run = SimpleNamespace(
        id=103,
        script_id=13,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="single_run",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/only-run",
                    "success": True,
                    "result": {"fields": {"title": "Only run"}},
                }
            ],
        },
        created_at=None,
    )
    rows = [newer_run, other_script_run, older_run]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.quality_improvement_profile(db, limit=25)

    assert result == {
        "profile": "whylogs-evidently-inspired-generated-quality-improvement-profile-v1",
        "source": "generated_script_runs.validation_outcome_summary_and_saved_information_summary",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_script_count": 2,
        "multi_run_script_count": 1,
        "improvement_status_counts": {"improving": 1, "insufficient_history": 1},
        "script_profile_limit": 10,
        "script_profile_count": 2,
        "script_profile_total_count": 2,
        "script_profile_truncated": False,
        "script_profiles": [
            {
                "script_id": 12,
                "run_count": 2,
                "first_run_id": 101,
                "latest_run_id": 104,
                "first_quality_score": 0.225,
                "latest_quality_score": 1.0,
                "quality_score_delta": 0.775,
                "saved_information_hit_rate_delta": 0.5,
                "low_noise_readable_rate_delta": 1.0,
                "failed_quality_metric_count_delta": -1,
                "failed_schema_field_count_delta": 0,
                "near_duplicate_candidate_count_delta": 0,
                "latest_acceptance_status": "accepted",
                "improvement_status": "improving",
            },
            {
                "script_id": 13,
                "run_count": 1,
                "first_run_id": 103,
                "latest_run_id": 103,
                "first_quality_score": 0.6,
                "latest_quality_score": 0.6,
                "quality_score_delta": 0.0,
                "saved_information_hit_rate_delta": 0.0,
                "low_noise_readable_rate_delta": 0.0,
                "failed_quality_metric_count_delta": 0,
                "failed_schema_field_count_delta": 0,
                "near_duplicate_candidate_count_delta": 0,
                "latest_acceptance_status": "needs_review",
                "improvement_status": "insufficient_history",
            },
        ],
        "quality_score_components": [
            "saved_information_hit_rate",
            "low_noise_readable_rate",
            "validation_quality_gate",
            "repair_pressure_penalty",
        ],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_script_profiles",
            "not_time_series_store",
            "not_model_training_signal",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Useful story" not in dumped
    assert "Old template title" not in dumped


def test_monitoring_change_evidence_profile_compares_compact_run_summaries_without_raw_payloads() -> None:
    older_run = SimpleNamespace(
        id=101,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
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
                    "url": "https://example.com/old-article",
                    "success": True,
                    "result": {"fields": {"title": "Old template title"}},
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {"metric": "max_template_noise_ratio", "actual": 0.8, "passed": False}
                        ]
                    },
                }
            ],
        },
        created_at=None,
    )
    newer_run = SimpleNamespace(
        id=104,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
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
                    "url": "https://example.com/new-article",
                    "success": True,
                    "result": {
                        "saved_records": [{"title": "Useful story", "url": "https://example.com/new-article"}],
                        "readability_signal": {
                            "is_probably_readable": True,
                            "template_noise_ratio": 0.1,
                            "useful_text_signature": {"digest": "digest-new"},
                        },
                        "selector_relocation_evidence": [
                            {
                                "field": "title",
                                "decision": "needs_review",
                                "best_similarity": 0.42,
                                "candidate_count": 3,
                                "raw_text": "Useful story must not leak",
                            }
                        ],
                    },
                    "benchmark_expectation": {
                        "quality_expectations": [
                            {"metric": "max_template_noise_ratio", "actual": 0.1, "passed": True}
                        ]
                    },
                }
            ],
        },
        created_at=None,
    )
    single_run = SimpleNamespace(
        id=103,
        script_id=13,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="single_run",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/only-run",
                    "success": True,
                    "result": {
                        "saved_records": [{"title": "Only run", "url": "https://example.com/only-run"}],
                        "readability_signal": {"useful_text_signature": {"digest": "digest-single"}},
                    },
                }
            ],
        },
        created_at=None,
    )
    rows = [newer_run, single_run, older_run]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.monitoring_change_evidence_profile(db, limit=25)

    assert result == {
        "profile": "changedetection-urlwatch-inspired-generated-monitoring-change-evidence-profile-v1",
        "source": "generated_script_runs.compact_monitoring_change_summaries",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_script_count": 2,
        "multi_run_script_count": 1,
        "drift_candidate_count": 1,
        "content_change_bucket_counts": {
            "increased_useful_text_digest": 1,
            "insufficient_history": 1,
        },
        "saved_information_delta_bucket_counts": {
            "insufficient_history": 1,
            "saved_information_stable": 1,
        },
        "schema_validation_delta_bucket_counts": {
            "insufficient_history": 1,
            "schema_validation_improved": 1,
        },
        "selector_drift_bucket_counts": {
            "insufficient_history": 1,
            "selector_drift_increased": 1,
        },
        "near_duplicate_rate_bucket_counts": {
            "insufficient_history": 1,
            "near_duplicate_pressure_stable": 1,
        },
        "recommended_review_action_counts": {"monitor": 1, "repair_selector_drift": 1},
        "evidence_profile_limit": 10,
        "evidence_profile_count": 2,
        "evidence_profile_total_count": 2,
        "evidence_profile_truncated": False,
        "evidence_profiles": [
            {
                "script_id": 12,
                "run_count": 2,
                "baseline_run_id": 101,
                "latest_run_id": 104,
                "content_change_bucket": "increased_useful_text_digest",
                "useful_text_digest_delta": 1,
                "saved_information_delta_bucket": "saved_information_stable",
                "saved_information_hit_rate_delta": 0.0,
                "schema_validation_delta_bucket": "schema_validation_improved",
                "failed_expectation_delta": -1,
                "selector_drift_bucket": "selector_drift_increased",
                "selector_drift_delta": 1,
                "near_duplicate_rate_bucket": "near_duplicate_pressure_stable",
                "near_duplicate_candidate_delta": 0,
                "latest_quality_gate_status": "passed",
                "recommended_review_action": "repair_selector_drift",
            },
            {
                "script_id": 13,
                "run_count": 1,
                "baseline_run_id": 103,
                "latest_run_id": 103,
                "content_change_bucket": "insufficient_history",
                "useful_text_digest_delta": 0,
                "saved_information_delta_bucket": "insufficient_history",
                "saved_information_hit_rate_delta": 0.0,
                "schema_validation_delta_bucket": "insufficient_history",
                "failed_expectation_delta": 0,
                "selector_drift_bucket": "insufficient_history",
                "selector_drift_delta": 0,
                "near_duplicate_rate_bucket": "insufficient_history",
                "near_duplicate_candidate_delta": 0,
                "latest_quality_gate_status": None,
                "recommended_review_action": "monitor",
            },
        ],
        "change_evidence_policy": {
            "normalization_reference": "changedetection-urlwatch-filter-before-diff",
            "stored_evidence": "bucket_counts_and_bounded_script_profiles",
            "raw_diff_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_evidence_profiles",
            "not_runtime_drift_detector",
            "not_schedule_daemon",
            "not_automation_request_creation",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://example.com" not in dumped
    assert "Useful story" not in dumped
    assert "Old template title" not in dumped


def test_saved_information_scorecard_bounds_field_profiles() -> None:
    fields = {f"field_{index:02d}": f"value-{index}" for index in range(12)}
    row = SimpleNamespace(
        id=101,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason=None,
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {"fields": fields},
                }
            ],
        },
        created_at=None,
    )
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: [row])))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.saved_information_scorecard(db, limit=25)

    assert result["field_profile_limit"] == 10
    assert result["field_profile_count"] == 10
    assert result["field_profile_total_count"] == 12
    assert result["field_profile_truncated"] is True
    assert result["field_profiles"] == [
        {"field": f"field_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_saved_information_scorecard_bounds_failed_quality_metric_profiles() -> None:
    row = SimpleNamespace(
        id=104,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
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
                    "result": {"fields": {"title": "Article"}},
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
        created_at=None,
    )
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: [row])))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.saved_information_scorecard(db, limit=25)

    assert result["failed_quality_metric_profile_limit"] == 10
    assert result["failed_quality_metric_profile_count"] == 10
    assert result["failed_quality_metric_profile_total_count"] == 12
    assert result["failed_quality_metric_profile_truncated"] is True
    assert result["failed_quality_metric_profiles"] == [
        {"metric": f"metric_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_saved_information_scorecard_bounds_failed_schema_field_profiles() -> None:
    row = SimpleNamespace(
        id=105,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        wire_api="responses",
        acceptance_status="needs_review",
        acceptance_reason="saved_information_schema_failed",
        samples_json=[],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/article/1",
                    "success": True,
                    "result": {"fields": {"title": "Article"}},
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
        created_at=None,
    )
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: [row])))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.saved_information_scorecard(db, limit=25)

    assert result["failed_schema_field_profile_limit"] == 10
    assert result["failed_schema_field_profile_count"] == 10
    assert result["failed_schema_field_profile_total_count"] == 12
    assert result["failed_schema_field_profile_truncated"] is True
    assert result["failed_schema_field_profiles"] == [
        {"field": f"field_{index:02d}", "run_count": 1} for index in range(10)
    ]


def test_generated_crawler_learning_backlog_profile_prioritizes_compact_improvement_signals() -> None:
    rows = [
        SimpleNamespace(
            id=701,
            script_id=31,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://private.example/bad-template",
                        "success": True,
                        "result": {
                            "fields": {"title": "Template shell"},
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.9,
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "actual": 0.9, "passed": False},
                                {"metric": "require_probably_readable", "actual": False, "passed": False},
                            ],
                            "schema_field_expectations": [
                                {"field": "author", "actual": "must-not-copy", "passed": False},
                            ],
                        },
                    },
                    {
                        "url": "https://private.example/runtime",
                        "success": False,
                        "error_kind": "TimeoutError: https://private.example/runtime token=abc",
                    },
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=702,
            script_id=32,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://private.example/good",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Useful", "url": "https://private.example/good"}],
                            "record_identity": {"key_fields": ["url"], "record_type": "article"},
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-good"},
                            },
                        },
                    }
                ],
            },
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.learning_backlog_profile(db, limit=25)

    assert result == {
        "profile": "evidently-guardrails-inspired-generated-learning-backlog-profile-v1",
        "source": "generated_script_runs.compact_quality_runtime_and_repair_summaries",
        "input_run_limit": 25,
        "input_run_count": 2,
        "input_run_truncated": False,
        "profiled_script_count": 2,
        "learning_backlog_item_limit": 10,
        "learning_backlog_item_count": 2,
        "learning_backlog_item_total_count": 2,
        "learning_backlog_truncated": False,
        "learning_priority_counts": {"critical": 1, "monitor": 1},
        "learning_signal_counts": {
            "accepted_baseline": 1,
            "low_noise_gap": 1,
            "runtime_failures": 1,
            "saved_information_gap": 1,
            "schema_failures": 1,
            "template_noise": 1,
            "validation_failures": 1,
        },
        "backlog_items": [
            {
                "script_id": 31,
                "latest_run_id": 701,
                "latest_acceptance_status": "needs_review",
                "learning_priority": "critical",
                "learning_score": 7.5,
                "signals": [
                    "validation_failures",
                    "template_noise",
                    "schema_failures",
                    "runtime_failures",
                    "saved_information_gap",
                    "low_noise_gap",
                ],
                "recommended_focus": [
                    "tighten_save_policy_template_noise",
                    "repair_schema_extraction",
                    "stabilize_runtime_execution",
                    "improve_saved_information_capture",
                ],
                "evidence": {
                    "failed_expectation_count": 3,
                    "failed_quality_metric_count": 2,
                    "failed_schema_field_count": 1,
                    "runtime_failed_trial_count": 1,
                    "saved_information_hit_rate": 0.5,
                    "low_noise_readable_rate": 0.0,
                    "near_duplicate_storage_skip_candidate_count": 0,
                    "selector_drift_failed_trial_count": 0,
                },
            },
            {
                "script_id": 32,
                "latest_run_id": 702,
                "latest_acceptance_status": "accepted",
                "learning_priority": "monitor",
                "learning_score": 0.5,
                "signals": ["accepted_baseline"],
                "recommended_focus": ["monitor_quality_regression"],
                "evidence": {
                    "failed_expectation_count": 0,
                    "failed_quality_metric_count": 0,
                    "failed_schema_field_count": 0,
                    "runtime_failed_trial_count": 0,
                    "saved_information_hit_rate": 1.0,
                    "low_noise_readable_rate": 1.0,
                    "near_duplicate_storage_skip_candidate_count": 0,
                    "selector_drift_failed_trial_count": 0,
                },
            },
        ],
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_backlog_items",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "Template shell" not in dumped
    assert "Useful" not in dumped
    assert "must-not-copy" not in dumped
    assert "token=abc" not in dumped


def test_generated_crawler_learning_backlog_profile_bounds_items() -> None:
    rows = [
        SimpleNamespace(
            id=800 + index,
            script_id=200 + index,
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
            generation_json={},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": f"https://private.example/{index}",
                        "success": False,
                        "error_kind": "TimeoutError",
                    }
                ],
            },
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.learning_backlog_profile(db, limit=25)

    assert result["learning_backlog_item_limit"] == 10
    assert result["learning_backlog_item_count"] == 10
    assert result["learning_backlog_item_total_count"] == 12
    assert result["learning_backlog_truncated"] is True
    assert [item["script_id"] for item in result["backlog_items"]] == list(range(200, 210))


def test_generated_crawler_learning_export_readiness_profile_shapes_compact_rows_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=901,
            script_id=41,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://private.example/template",
                        "success": True,
                        "result": {
                            "fields": {"title": "Template shell"},
                            "readability_signal": {"is_probably_readable": False, "template_noise_ratio": 0.9},
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "actual": 0.9, "passed": False},
                            ],
                            "schema_field_expectations": [
                                {"field": "author", "actual": "must-not-copy", "passed": False},
                            ],
                        },
                    },
                    {"url": "https://private.example/runtime", "success": False, "error_kind": "TimeoutError token=abc"},
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=902,
            script_id=42,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://private.example/good",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Useful", "url": "https://private.example/good"}],
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-good"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "require_probably_readable", "actual": True, "passed": True},
                            ],
                            "schema_field_expectations": [],
                        },
                    }
                ],
            },
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.learning_export_readiness_profile(db, limit=25)

    assert result["profile"] == "label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1"
    assert result["source"] == "generated_script_runs.compact_learning_summaries"
    assert result["input_run_limit"] == 25
    assert result["input_run_count"] == 2
    assert result["export_ready_run_count"] == 1
    assert result["export_readiness_counts"] == {"export_ready": 1, "needs_manual_review_label": 1}
    assert result["learning_priority_counts"] == {"critical": 1, "monitor": 1}
    assert result["learning_signal_counts"] == {
        "accepted_baseline": 1,
        "low_noise_gap": 1,
        "runtime_failures": 1,
        "saved_information_gap": 1,
        "schema_failures": 1,
        "template_noise": 1,
        "validation_failures": 1,
    }
    assert result["evidence_coverage"] == {
        "validation_outcome_coverage_rate": 1.0,
        "saved_information_coverage_rate": 1.0,
        "runtime_failure_coverage_rate": 0.5,
        "selector_evidence_coverage_rate": 0.0,
        "learning_signal_coverage_rate": 0.5,
    }
    assert result["export_row_profile_limit"] == 10
    assert result["export_row_profile_count"] == 2
    assert result["export_row_profile_truncated"] is False
    assert result["export_row_profiles"][0] == {
        "script_id": 41,
        "run_id": 901,
        "acceptance_status": "needs_review",
        "export_readiness_status": "export_ready",
        "learning_priority": "critical",
        "learning_score": 6.5,
        "learning_signals": [
            "validation_failures",
            "template_noise",
            "schema_failures",
            "runtime_failures",
            "saved_information_gap",
            "low_noise_gap",
        ],
        "recommended_focus": [
            "tighten_save_policy_template_noise",
            "repair_schema_extraction",
            "stabilize_runtime_execution",
            "improve_saved_information_capture",
        ],
        "validation_evidence_present": True,
        "saved_information_evidence_present": True,
        "runtime_failure_evidence_present": True,
        "selector_evidence_present": False,
        "learning_signal_present": True,
        "quality_counters": {
            "failed_expectation_count": 2,
            "failed_quality_metric_count": 1,
            "failed_schema_field_count": 1,
            "runtime_failed_trial_count": 1,
            "selector_drift_failed_trial_count": 0,
        },
        "saved_information_rates": {
            "saved_information_hit_rate": 0.5,
            "low_noise_readable_rate": 0.0,
            "near_duplicate_storage_skip_candidate_count": 0,
        },
        "label_requirements": {
            "human_review_label_required": False,
            "promotion_decision_required": False,
            "repair_outcome_required": False,
        },
    }
    assert result["export_row_profiles"][1]["export_readiness_status"] == "needs_manual_review_label"
    assert result["export_partition_contract"]["evidence_schema_version"] == "generated-learning-export-row-v1"
    assert result["export_partition_contract"]["raw_text_persisted"] is False
    assert "not_runtime_export_job" in result["limitations"]
    assert "not_snapshot_writer" in result["limitations"]
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "Template shell" not in dumped
    assert "Useful" not in dumped
    assert "must-not-copy" not in dumped
    assert "token=abc" not in dumped


def test_generated_crawler_learning_export_readiness_profile_bounds_rows() -> None:
    rows = [
        SimpleNamespace(
            id=950 + index,
            script_id=300 + index,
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
            generation_json={},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": f"https://private.example/{index}",
                        "success": False,
                        "error_kind": "TimeoutError",
                    }
                ],
            },
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.learning_export_readiness_profile(db, limit=25)

    assert result["export_row_profile_limit"] == 10
    assert result["export_row_profile_count"] == 10
    assert result["export_row_profile_total_count"] == 12
    assert result["export_row_profile_truncated"] is True
    assert [item["script_id"] for item in result["export_row_profiles"]] == list(range(300, 310))


def test_generated_crawler_learning_sample_manifest_profile_builds_deterministic_compact_entries() -> None:
    rows = [
        SimpleNamespace(
            id=901,
            script_id=41,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://private.example/template",
                        "success": True,
                        "result": {
                            "fields": {"title": "Template shell"},
                            "readability_signal": {"is_probably_readable": False, "template_noise_ratio": 0.9},
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "actual": 0.9, "passed": False},
                            ],
                            "schema_field_expectations": [
                                {"field": "author", "actual": "must-not-copy", "passed": False},
                            ],
                        },
                    },
                    {"url": "https://private.example/runtime", "success": False, "error_kind": "TimeoutError token=abc"},
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=902,
            script_id=42,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://private.example/good",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Useful", "url": "https://private.example/good"}],
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-good"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "require_probably_readable", "actual": True, "passed": True},
                            ],
                            "schema_field_expectations": [],
                        },
                    }
                ],
            },
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.learning_sample_manifest_profile(db, limit=25)

    assert result["profile"] == "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-profile-v1"
    assert result["source"] == "generated_script_runs.compact_learning_export_rows"
    assert result["input_run_limit"] == 25
    assert result["input_run_count"] == 2
    assert result["manifest_entry_limit"] == 10
    assert result["manifest_entry_count"] == 2
    assert result["manifest_entry_total_count"] == 2
    assert result["manifest_entry_truncated"] is False
    assert result["split_counts"] == {"holdout": 1, "train": 1}
    assert result["export_readiness_counts"] == {"export_ready": 1, "needs_manual_review_label": 1}
    assert result["learning_priority_counts"] == {"critical": 1, "monitor": 1}
    assert result["label_requirement_counts"] == {"human_review_label_required": 1}
    assert result["manifest_entries"][0] == {
        "profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-entry-v1",
        "sample_key_hash_prefix": "8d505c611994b94e",
        "script_id": 41,
        "run_id": 901,
        "evidence_schema_version": "generated-learning-export-row-v1",
        "split": "holdout",
        "split_bucket": 0,
        "acceptance_status": "needs_review",
        "export_readiness_status": "export_ready",
        "learning_priority": "critical",
        "learning_score": 6.5,
        "learning_signal_count": 6,
        "recommended_focus_count": 4,
        "validation_evidence_present": True,
        "saved_information_evidence_present": True,
        "runtime_failure_evidence_present": True,
        "selector_evidence_present": False,
        "learning_signal_present": True,
        "quality_counters": {
            "failed_expectation_count": 2,
            "failed_quality_metric_count": 1,
            "failed_schema_field_count": 1,
            "runtime_failed_trial_count": 1,
            "selector_drift_failed_trial_count": 0,
        },
        "saved_information_rates": {
            "saved_information_hit_rate": 0.5,
            "low_noise_readable_rate": 0.0,
            "near_duplicate_storage_skip_candidate_count": 0,
        },
        "label_requirements": {
            "human_review_label_required": False,
            "promotion_decision_required": False,
            "repair_outcome_required": False,
        },
        "raw_url_returned": False,
        "raw_text_returned": False,
        "raw_field_values_returned": False,
        "raw_prompt_returned": False,
        "raw_completion_returned": False,
    }
    assert result["manifest_entries"][1]["sample_key_hash_prefix"] == "aad5f8428ceffa15"
    assert result["manifest_entries"][1]["split"] == "train"
    assert result["sample_manifest_contract"] == {
        "profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-contract-v1",
        "sample_key": "generated_learning_sample_v1:script_id:run_id:evidence_schema_version",
        "sample_key_hash_returned": True,
        "split_policy": "deterministic_sha256_mod_5_holdout",
        "holdout_bucket_modulus": 5,
        "holdout_bucket_value": 0,
        "feature_source": "compact_generated_run_learning_export_row",
        "label_source": "human_review_or_promotion_or_repair_outcome_future_label",
        "raw_url_persisted": False,
        "raw_text_persisted": False,
        "raw_field_values_persisted": False,
        "raw_script_source_persisted": False,
        "raw_prompt_persisted": False,
        "raw_completion_persisted": False,
    }
    assert "not_training_sample_table" in result["limitations"]
    assert "not_holdout_dataset_store" in result["limitations"]
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "Template shell" not in dumped
    assert "Useful" not in dumped
    assert "must-not-copy" not in dumped
    assert "token=abc" not in dumped


def test_record_learning_sample_label_writes_compact_label_without_raw_values() -> None:
    service = GeneratedScriptRunService()
    db = _LearningSampleLabelDb()

    result = service.record_learning_sample_label(
        db,
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_id="reviewer@example.com",
        label_metadata={
            "label_reason": "passed",
            "raw_url": "https://private.example/secret",
            "raw_field_value": "do-not-store",
        },
    )

    assert result["profile"] == "label-studio-mlflow-delta-inspired-generated-learning-sample-label-record-v1"
    assert result["inserted_label_count"] == 1
    assert result["already_recorded_label_count"] == 0
    assert db.committed is True
    assert db.added[0].label_key.startswith("generated-learning-sample-label:")
    assert db.added[0].reviewer_hash_prefix == hashlib.sha256(b"reviewer@example.com").hexdigest()[:16]
    assert db.added[0].label_json["label_metadata"] == {"label_reason": "passed"}
    assert result["label"]["sample_key_hash_prefix"] == "8d505c611994b94e"
    assert result["label"]["reviewer_identity_returned"] is False
    assert result["label_contract"]["raw_text_persisted"] is False
    assert "not_training_sample_table" in result["limitations"]
    dumped = json.dumps({"result": result, "row_json": db.added[0].label_json})
    assert "reviewer@example.com" not in dumped
    assert "https://private.example" not in dumped
    assert "do-not-store" not in dumped

    duplicate = service.record_learning_sample_label(
        db,
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_id="reviewer@example.com",
    )
    assert duplicate["inserted_label_count"] == 0
    assert duplicate["already_recorded_label_count"] == 1


def test_learning_sample_label_profile_summarizes_compact_labels() -> None:
    service = GeneratedScriptRunService()
    first = GeneratedLearningSampleLabel(
        id=1,
        label_key="generated-learning-sample-label:first",
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_hash_prefix="a" * 16,
        label_json={},
    )
    first.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    second = GeneratedLearningSampleLabel(
        id=2,
        label_key="generated-learning-sample-label:second",
        sample_key_hash_prefix="aad5f8428ceffa15",
        script_id=42,
        run_id=902,
        evidence_schema_version="generated-learning-export-row-v1",
        split="train",
        label_kind="topic_relevance",
        label_value="relevant",
        label_status="recorded",
        confidence_bucket="medium",
        source="manual_review",
        reviewer_hash_prefix="b" * 16,
        label_json={},
    )
    second.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    db = _LearningSampleLabelDb([first, second])

    result = service.learning_sample_label_profile(db, limit=10, label_status="recorded")

    assert result["profile"] == "label-studio-mlflow-delta-inspired-generated-learning-sample-label-profile-v1"
    assert result["authoritative_learning_sample_label_ledger"] is True
    assert result["label_count"] == 2
    assert result["split_counts"] == {"holdout": 1, "train": 1}
    assert result["label_kind_counts"] == {"topic_relevance": 1, "usefulness": 1}
    assert result["label_value_counts"] == {"relevant": 1, "useful": 1}
    assert result["label_status_counts"] == {"recorded": 2}
    assert result["labels"][0]["raw_text_returned"] is False
    assert result["label_contract"]["sample_key_source"] == "learning_sample_manifest_profile.sample_key_hash_prefix"
    assert "not_raw_sample_warehouse" in result["limitations"]


def test_learning_holdout_label_readiness_profile_joins_manifest_hashes_without_raw_samples() -> None:
    rows = [
        SimpleNamespace(
            id=901,
            script_id=41,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://private.example/template",
                        "success": True,
                        "result": {
                            "fields": {"title": "Template shell"},
                            "readability_signal": {"is_probably_readable": False, "template_noise_ratio": 0.9},
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "actual": 0.9, "passed": False},
                            ],
                            "schema_field_expectations": [],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=902,
            script_id=42,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={"stage": "evaluate", "trial_results": []},
            created_at=None,
        ),
    ]
    label = GeneratedLearningSampleLabel(
        id=1,
        label_key="generated-learning-sample-label:first",
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_hash_prefix="a" * 16,
        label_json={},
    )
    label.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)

    class _Db(_LearningSampleLabelDb):
        def query(self, model):
            if model is GeneratedScriptRun:
                return SimpleNamespace(
                    order_by=lambda *_args: SimpleNamespace(
                        limit=lambda limit: SimpleNamespace(all=lambda: rows[:limit])
                    )
                )
            return super().query(model)

    db = _Db([label])
    service = GeneratedScriptRunService()

    result = service.learning_holdout_label_readiness_profile(
        db,
        limit=25,
        min_label_coverage_ratio=0.8,
    )

    assert result["profile"] == "label-studio-mlflow-inspired-generated-learning-holdout-label-readiness-profile-v1"
    assert result["readiness_status"] == "holdout_label_ready"
    assert result["holdout_sample_count"] == 1
    assert result["labeled_holdout_sample_count"] == 1
    assert result["holdout_label_coverage_ratio"] == 1.0
    assert result["label_kind_counts"] == {"usefulness": 1}
    assert result["missing_holdout_label_entries"] == []
    assert result["holdout_policy"]["raw_sample_materialized"] is False
    assert "not_holdout_dataset_store" in result["limitations"]
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "Template shell" not in dumped


def test_learning_label_studio_task_export_profile_builds_compact_tasks_without_raw_samples() -> None:
    rows = [
        SimpleNamespace(
            id=901,
            script_id=41,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate", "prompt": "must-not-copy"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://private.example/template",
                        "success": True,
                        "result": {
                            "fields": {"title": "Template shell"},
                            "readability_signal": {"is_probably_readable": False, "template_noise_ratio": 0.9},
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "actual": 0.9, "passed": False},
                            ],
                            "schema_field_expectations": [],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=902,
            script_id=42,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={"stage": "evaluate", "trial_results": []},
            created_at=None,
        ),
    ]
    label = GeneratedLearningSampleLabel(
        id=1,
        label_key="generated-learning-sample-label:first",
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_hash_prefix="a" * 16,
        label_json={"raw_url": "https://private.example/secret"},
    )
    label.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)

    class _Db(_LearningSampleLabelDb):
        def query(self, model):
            if model is GeneratedScriptRun:
                return SimpleNamespace(
                    order_by=lambda *_args: SimpleNamespace(
                        limit=lambda limit: SimpleNamespace(all=lambda: rows[:limit])
                    )
                )
            return super().query(model)

    service = GeneratedScriptRunService()
    result = service.learning_label_studio_task_export_profile(
        _Db([label]),
        limit=25,
        split="holdout",
        label_status="recorded",
    )

    assert result["profile"] == "label-studio-inspired-generated-learning-task-export-profile-v1"
    assert result["source"] == "learning_sample_manifest_profile_and_generated_learning_sample_labels"
    assert result["task_count"] == 1
    assert result["label_task_status_counts"] == {"already_labeled": 1}
    assert result["existing_label_kind_counts"] == {"usefulness": 1}
    assert result["task_entries"][0]["profile"] == "label-studio-inspired-generated-learning-task-export-entry-v1"
    assert result["task_entries"][0]["sample_key_hash_prefix"] == "8d505c611994b94e"
    assert result["task_entries"][0]["existing_label_count"] == 1
    assert result["task_entries"][0]["existing_label_kinds"] == ["usefulness"]
    assert result["task_entries"][0]["data"]["sample_key_hash_prefix"] == "8d505c611994b94e"
    assert result["label_studio_contract"]["task_data_shape"] == "compact_sample_metadata_only"
    assert result["label_studio_contract"]["external_sample_lookup_required"] is True
    assert "bounded_label_studio_task_export_profile" in result["limitations"]
    assert "not_label_studio_api_sync" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://private.example" not in dumped
    assert "Template shell" not in dumped
    assert "must-not-copy" not in dumped


def test_learning_holdout_dataset_package_profile_builds_compact_rows_without_raw_samples() -> None:
    rows = [
        SimpleNamespace(
            id=901,
            script_id=41,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate", "prompt": "must-not-copy"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://private.example/template",
                        "success": True,
                        "result": {
                            "fields": {"title": "Template shell"},
                            "readability_signal": {"is_probably_readable": False, "template_noise_ratio": 0.9},
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "actual": 0.9, "passed": False},
                            ],
                            "schema_field_expectations": [],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=902,
            script_id=42,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status="accepted",
            acceptance_reason="all_trials_succeeded",
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={"stage": "evaluate", "trial_results": []},
            created_at=None,
        ),
    ]
    label = GeneratedLearningSampleLabel(
        id=1,
        label_key="generated-learning-sample-label:first",
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_hash_prefix="a" * 16,
        label_json={"raw_field_value": "do-not-export"},
    )
    label.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)

    class _Db(_LearningSampleLabelDb):
        def query(self, model):
            if model is GeneratedScriptRun:
                return SimpleNamespace(
                    order_by=lambda *_args: SimpleNamespace(
                        limit=lambda limit: SimpleNamespace(all=lambda: rows[:limit])
                    )
                )
            return super().query(model)

    service = GeneratedScriptRunService()
    result = service.learning_holdout_dataset_package_profile(
        _Db([label]),
        limit=25,
        min_label_coverage_ratio=0.8,
    )

    assert result["profile"] == "mlflow-delta-inspired-generated-learning-holdout-dataset-package-profile-v1"
    assert result["package_status"] == "package_ready"
    assert result["holdout_sample_count"] == 1
    assert result["labeled_holdout_sample_count"] == 1
    assert result["holdout_label_coverage_ratio"] == 1.0
    assert result["label_kind_counts"] == {"usefulness": 1}
    assert result["label_value_counts"] == {"useful": 1}
    assert result["dataset_rows"][0]["profile"] == "mlflow-delta-inspired-generated-learning-holdout-dataset-row-v1"
    assert result["dataset_rows"][0]["sample_key_hash_prefix"] == "8d505c611994b94e"
    assert result["dataset_rows"][0]["label_kinds"] == ["usefulness"]
    assert result["dataset_contract"]["row_shape"] == "compact_holdout_sample_label_metadata"
    assert result["dataset_contract"]["raw_sample_materialized"] is False
    assert "compact_holdout_dataset_package_profile" in result["limitations"]
    dumped = json.dumps(result, sort_keys=True)
    assert "https://private.example" not in dumped
    assert "Template shell" not in dumped
    assert "must-not-copy" not in dumped
    assert "do-not-export" not in dumped


def test_learning_sample_label_ledgers_skip_removed_tables_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    service = GeneratedScriptRunService()

    record = service.record_learning_sample_label(
        db,
        sample_key_hash_prefix="8d505c611994b94e",
        script_id=41,
        run_id=901,
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        label_status="recorded",
        confidence_bucket="high",
        source="manual_review",
        reviewer_id="reviewer@example.com",
        label_metadata={"raw_url": "https://private.example/secret"},
    )
    profile = service.learning_sample_label_profile(db, limit=10, label_status="recorded")
    readiness = service.learning_holdout_label_readiness_profile(db, limit=10)
    tasks = service.learning_label_studio_task_export_profile(db, limit=10, split="holdout")
    package = service.learning_holdout_dataset_package_profile(db, limit=10)

    assert record["record_status"] == "not_persisted_removed_ledger"
    assert record["removed_table"] == "generated_learning_sample_labels"
    assert record["removed_ledger_table_query"] is False
    assert record["label"] is None
    assert profile["authoritative_learning_sample_label_ledger"] is False
    assert profile["ledger_status"] == "skipped_removed_ledger"
    assert profile["removed_table"] == "generated_learning_sample_labels"
    assert profile["removed_ledger_table_query"] is False
    assert readiness["ledger_status"] == "skipped_removed_ledger"
    assert readiness["removed_ledger_table_query"] is False
    assert readiness["readiness_status"] == "no_holdout_samples"
    assert tasks["ledger_status"] == "skipped_removed_ledger"
    assert tasks["removed_ledger_table_query"] is False
    assert package["ledger_status"] == "skipped_removed_ledger"
    assert package["removed_ledger_table_query"] is False
    dumped = json.dumps([record, profile, readiness, tasks, package], sort_keys=True)
    assert "reviewer@example.com" not in dumped
    assert "https://private.example" not in dumped


def test_record_learning_snapshot_manifest_writes_compact_manifest_without_raw_values() -> None:
    service = GeneratedScriptRunService()
    db = _LearningSnapshotManifestDb()

    result = service.record_learning_snapshot_manifest(
        db,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_digest_prefix="a" * 16,
        content_digest_prefix="b" * 16,
        input_profile_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=160,
        byte_count=4096,
        manifest_metadata={
            "export_job_id": "job-20260525",
            "raw_url": "https://private.example/secret",
            "source_profile": "learning-export-readiness",
        },
    )

    assert result["profile"] == "delta-openlineage-inspired-generated-learning-snapshot-manifest-record-v1"
    assert result["inserted_manifest_count"] == 1
    assert result["already_recorded_manifest_count"] == 0
    assert db.committed is True
    assert db.added[0].manifest_run_key.startswith("generated-learning-snapshot-manifest:")
    assert db.added[0].manifest_json["manifest_metadata"] == {
        "export_job_id": "job-20260525",
        "source_profile": "learning-export-readiness",
    }
    assert result["manifest"]["manifest_digest_prefix"] == "a" * 16
    assert result["manifest_contract"]["raw_text_persisted"] is False
    assert "not_delta_table" in result["limitations"]
    dumped = json.dumps({"result": result, "row_json": db.added[0].manifest_json})
    assert "https://private.example" not in dumped
    assert "secret" not in dumped

    duplicate = service.record_learning_snapshot_manifest(
        db,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_digest_prefix="a" * 16,
    )
    assert duplicate["inserted_manifest_count"] == 0
    assert duplicate["already_recorded_manifest_count"] == 1


def test_learning_snapshot_manifest_profile_summarizes_compact_manifest_ledger() -> None:
    service = GeneratedScriptRunService()
    first = GeneratedLearningSnapshotManifest(
        id=1,
        manifest_run_key="generated-learning-snapshot-manifest:first",
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_status="recorded",
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=160,
        byte_count=4096,
        manifest_digest_prefix="a" * 16,
        content_digest_prefix="b" * 16,
        input_profile_digest_prefix="c" * 16,
        manifest_json={},
    )
    first.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    second = GeneratedLearningSnapshotManifest(
        id=2,
        manifest_run_key="generated-learning-snapshot-manifest:second",
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=8,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_status="ready",
        source_run_watermark=903,
        source_label_watermark=18,
        row_count=2000,
        training_row_count=1600,
        holdout_row_count=400,
        labeled_holdout_row_count=320,
        byte_count=8192,
        manifest_digest_prefix="d" * 16,
        content_digest_prefix="e" * 16,
        input_profile_digest_prefix="f" * 16,
        manifest_json={},
    )
    second.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    db = _LearningSnapshotManifestDb([first, second])

    result = service.learning_snapshot_manifest_profile(db, limit=10)

    assert result["profile"] == "delta-openlineage-inspired-generated-learning-snapshot-manifest-profile-v1"
    assert result["authoritative_learning_snapshot_manifest_ledger"] is True
    assert result["manifest_count"] == 2
    assert result["manifest_status_counts"] == {"ready": 1, "recorded": 1}
    assert result["total_row_count"] == 3000
    assert result["total_training_row_count"] == 2400
    assert result["total_holdout_row_count"] == 600
    assert result["total_labeled_holdout_row_count"] == 480
    assert result["total_byte_count"] == 12288
    assert result["manifests"][0]["raw_text_returned"] is False
    assert "not_raw_sample_warehouse" in result["limitations"]


def test_enqueue_learning_snapshot_export_work_items_from_manifest_ledger_without_raw_values() -> None:
    service = GeneratedScriptRunService()
    manifest = GeneratedLearningSnapshotManifest(
        id=1,
        manifest_run_key="generated-learning-snapshot-manifest:first",
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_status="recorded",
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        manifest_digest_prefix="a" * 16,
        content_digest_prefix="b" * 16,
        input_profile_digest_prefix="c" * 16,
        manifest_json={"raw_url": "https://private.example/secret"},
    )
    manifest.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    db = _LearningSnapshotManifestDb([manifest])

    result = service.enqueue_learning_snapshot_export_work_items(db, limit=10)

    assert result["profile"] == "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-enqueue-v1"
    assert result["inserted_work_item_count"] == 1
    assert result["already_enqueued_work_item_count"] == 0
    assert db.committed is True
    assert db.added[0].work_item_key.startswith("generated-learning-snapshot-export-work-item:")
    assert db.added[0].export_kind == "compact_learning_rows"
    assert db.added[0].export_status == "pending"
    assert db.added[0].priority_score == 26
    assert db.added[0].manifest_run_key_hash_prefix == hashlib.sha256(
        b"generated-learning-snapshot-manifest:first"
    ).hexdigest()[:16]
    assert result["work_item_profiles"][0]["raw_text_returned"] is False
    assert "not_snapshot_writer" in result["limitations"]
    dumped = json.dumps({"result": result, "row_json": db.added[0].work_item_json})
    assert "https://private.example" not in dumped
    assert "secret" not in dumped

    duplicate = service.enqueue_learning_snapshot_export_work_items(db, limit=10)
    assert duplicate["inserted_work_item_count"] == 0
    assert duplicate["already_enqueued_work_item_count"] == 1


def test_learning_snapshot_export_work_item_profile_summarizes_pending_queue() -> None:
    service = GeneratedScriptRunService()
    first = GeneratedLearningSnapshotExportWorkItem(
        id=1,
        work_item_key="generated-learning-snapshot-export-work-item:first",
        manifest_id=1,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        export_kind="compact_learning_rows",
        export_status="pending",
        priority_score=26,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="a" * 16,
        manifest_digest_prefix="b" * 16,
        content_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        work_item_json={},
    )
    first.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    second = GeneratedLearningSnapshotExportWorkItem(
        id=2,
        work_item_key="generated-learning-snapshot-export-work-item:second",
        manifest_id=2,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=8,
        export_kind="holdout_learning_rows",
        export_status="completed",
        priority_score=10,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="d" * 16,
        manifest_digest_prefix="e" * 16,
        content_digest_prefix="f" * 16,
        source_run_watermark=903,
        source_label_watermark=18,
        row_count=2000,
        training_row_count=1600,
        holdout_row_count=400,
        labeled_holdout_row_count=300,
        byte_count=8192,
        work_item_json={},
    )
    second.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    db = _LearningSnapshotManifestDb([first, second])

    result = service.learning_snapshot_export_work_item_profile(db, limit=10, snapshot_id="snapshot-20260525")

    assert result["profile"] == "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-profile-v1"
    assert result["authoritative_learning_snapshot_export_work_queue"] is True
    assert result["work_item_count"] == 2
    assert result["export_status_counts"] == {"completed": 1, "pending": 1}
    assert result["export_kind_counts"] == {"compact_learning_rows": 1, "holdout_learning_rows": 1}
    assert result["total_row_count"] == 3000
    assert result["total_byte_count"] == 12288
    assert result["work_items"][0]["raw_script_source_returned"] is False
    assert "not_delta_table" in result["limitations"]


def test_learning_snapshot_manifest_and_enqueue_ledgers_skip_removed_tables_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    service = GeneratedScriptRunService()

    record = service.record_learning_snapshot_manifest(
        db,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_digest_prefix="a" * 16,
        content_digest_prefix="b" * 16,
        input_profile_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=160,
        byte_count=4096,
        manifest_metadata={"raw_url": "https://private.example/secret"},
    )
    manifest_profile = service.learning_snapshot_manifest_profile(db, limit=10, manifest_status="recorded")
    enqueue = service.enqueue_learning_snapshot_export_work_items(db, limit=10)
    work_profile = service.learning_snapshot_export_work_item_profile(
        db,
        limit=10,
        export_status="pending",
        snapshot_id="snapshot-20260525",
    )

    assert record["record_status"] == "not_persisted_removed_ledger"
    assert record["removed_table"] == "generated_learning_snapshot_manifests"
    assert record["removed_ledger_table_query"] is False
    assert record["manifest"] is None
    assert manifest_profile["authoritative_learning_snapshot_manifest_ledger"] is False
    assert manifest_profile["ledger_status"] == "skipped_removed_ledger"
    assert manifest_profile["removed_table"] == "generated_learning_snapshot_manifests"
    assert manifest_profile["removed_ledger_table_query"] is False
    assert enqueue["enqueue_status"] == "skipped_removed_ledger"
    assert enqueue["removed_tables"] == [
        "generated_learning_snapshot_manifests",
        "generated_learning_snapshot_export_work_items",
    ]
    assert enqueue["removed_ledger_table_query"] is False
    assert work_profile["authoritative_learning_snapshot_export_work_queue"] is False
    assert work_profile["queue_status"] == "skipped_removed_queue"
    assert work_profile["removed_table"] == "generated_learning_snapshot_export_work_items"
    assert work_profile["removed_ledger_table_query"] is False
    dumped = json.dumps([record, manifest_profile, enqueue, work_profile], sort_keys=True)
    assert "https://private.example" not in dumped


def test_learning_snapshot_export_worker_lifecycle_skips_removed_queue_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    service = GeneratedScriptRunService()
    now = datetime(2026, 5, 25, 12, 0, tzinfo=timezone.utc)

    claim = service.claim_next_learning_snapshot_export_work_item(
        db,
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=300,
        now=now,
    )
    heartbeat = service.heartbeat_learning_snapshot_export_work_item(
        db,
        work_item_id=1,
        worker_id="snapshot-worker-a",
        claim_token="claim-token",
        worker_stage="exporting",
        progress_summary={"raw_url": "https://private.example/secret", "row_count": 10},
    )
    completion = service.complete_learning_snapshot_export_work_item(
        db,
        work_item_id=1,
        worker_id="snapshot-worker-a",
        claim_token="claim-token",
        completion_status="completed",
        completion_summary={"raw_url": "https://private.example/secret", "row_count": 10},
    )
    reclaim = service.reclaim_expired_learning_snapshot_export_work_items(
        db,
        limit=10,
        max_attempt_count=3,
    )
    processed = service.process_claimed_learning_snapshot_export_work_item(
        db,
        work_item_id=1,
        worker_id="snapshot-worker-a",
        claim_token="claim-token",
        complete=True,
        now=now,
    )
    tick = service.learning_snapshot_export_worker_tick(
        db,
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=300,
        complete=True,
        now=now,
    )

    assert claim["claim_next_result"] == "skipped_removed_queue"
    assert claim["queue_status"] == "skipped_removed_queue"
    assert claim["removed_ledger_table_query"] is False
    assert claim["claim_token"] is None
    assert heartbeat["heartbeat_result"] == "work_item_not_found"
    assert heartbeat["queue_status"] == "skipped_removed_queue"
    assert heartbeat["removed_ledger_table_query"] is False
    assert completion["completion_result"] == "work_item_not_found"
    assert completion["queue_status"] == "skipped_removed_queue"
    assert completion["removed_ledger_table_query"] is False
    assert reclaim["reclaim_status"] == "skipped_removed_queue"
    assert reclaim["removed_ledger_table_query"] is False
    assert processed["process_result"] == "skipped_removed_queue"
    assert processed["queue_status"] == "skipped_removed_queue"
    assert processed["removed_ledger_table_query"] is False
    assert tick["worker_tick_result"] == "no_pending_work_item"
    assert tick["claim_result"]["queue_status"] == "skipped_removed_queue"
    dumped = json.dumps([claim, heartbeat, completion, reclaim, processed, tick], sort_keys=True)
    assert "https://private.example" not in dumped
    assert "claim-token" not in dumped


def test_learning_snapshot_export_work_item_claim_heartbeat_and_complete_are_token_checked() -> None:
    service = GeneratedScriptRunService()
    row = GeneratedLearningSnapshotExportWorkItem(
        id=1,
        work_item_key="generated-learning-snapshot-export-work-item:pending",
        manifest_id=1,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        export_kind="compact_learning_rows",
        export_status="pending",
        priority_score=26,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="a" * 16,
        manifest_digest_prefix="b" * 16,
        content_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        attempt_count=0,
        work_item_json={},
    )
    row.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    db = _LearningSnapshotManifestDb([row])

    claim = service.claim_next_learning_snapshot_export_work_item(
        db,
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=300,
    )

    assert claim["profile"] == "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-claim-next-v1"
    assert claim["claim_next_result"] == "claimed"
    assert claim["claim_token"]
    assert row.export_status == "claimed"
    assert row.claim_token_hash != claim["claim_token"]
    assert row.claim_token_hash_prefix == claim["claim_token_hash_prefix"]
    assert row.attempt_count == 1
    assert claim["work_item"]["worker_id_hash_prefix"] == hashlib.sha256(b"snapshot-worker-a").hexdigest()[:16]

    bad = service.heartbeat_learning_snapshot_export_work_item(
        db,
        work_item_id=1,
        worker_id="snapshot-worker-a",
        claim_token="wrong-token",
        worker_stage="exporting",
    )
    assert bad["heartbeat_result"] == "claim_token_mismatch"

    heartbeat = service.heartbeat_learning_snapshot_export_work_item(
        db,
        work_item_id=1,
        worker_id="snapshot-worker-a",
        claim_token=claim["claim_token"],
        worker_stage="writing_manifest",
        progress_summary={
            "row_count": 1000,
            "raw_url": "https://private.example/secret",
            "result_kind": "manifest_written",
        },
    )
    assert heartbeat["heartbeat_result"] == "recorded"
    assert heartbeat["progress_summary"] == {"result_kind": "manifest_written", "row_count": 1000}
    assert row.last_heartbeat_at is not None

    complete = service.complete_learning_snapshot_export_work_item(
        db,
        work_item_id=1,
        worker_id="snapshot-worker-a",
        claim_token=claim["claim_token"],
        completion_status="completed",
        completion_summary={"byte_count": 4096, "result_kind": "verified"},
    )
    assert complete["completion_result"] == "completed"
    assert row.export_status == "completed"
    assert row.claim_token_hash is None
    assert complete["claim_token_returned"] is False
    assert complete["snapshot_writer_executed"] is False
    dumped = json.dumps(complete)
    assert "https://private.example" not in dumped


def test_reclaim_expired_learning_snapshot_export_work_items_resets_or_fails_claims() -> None:
    service = GeneratedScriptRunService()
    expired = GeneratedLearningSnapshotExportWorkItem(
        id=1,
        work_item_key="generated-learning-snapshot-export-work-item:expired",
        manifest_id=1,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        export_kind="compact_learning_rows",
        export_status="claimed",
        priority_score=26,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="a" * 16,
        manifest_digest_prefix="b" * 16,
        content_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        worker_id="worker-a",
        claim_token_hash="a" * 64,
        claim_token_hash_prefix="a" * 16,
        claim_expires_at=datetime(2026, 5, 25, tzinfo=timezone.utc),
        attempt_count=1,
        work_item_json={},
    )
    exhausted = GeneratedLearningSnapshotExportWorkItem(
        id=2,
        work_item_key="generated-learning-snapshot-export-work-item:exhausted",
        manifest_id=1,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=8,
        export_kind="compact_learning_rows",
        export_status="claimed",
        priority_score=26,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="d" * 16,
        manifest_digest_prefix="e" * 16,
        content_digest_prefix="f" * 16,
        source_run_watermark=903,
        source_label_watermark=18,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        worker_id="worker-b",
        claim_token_hash="b" * 64,
        claim_token_hash_prefix="b" * 16,
        claim_expires_at=datetime(2026, 5, 25, tzinfo=timezone.utc),
        attempt_count=3,
        work_item_json={},
    )
    db = _LearningSnapshotManifestDb([expired, exhausted])

    result = service.reclaim_expired_learning_snapshot_export_work_items(
        db,
        limit=10,
        max_attempt_count=3,
    )

    assert result["profile"] == "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-expired-claim-reclaim-v1"
    assert result["reclaimed_work_item_count"] == 1
    assert result["failed_work_item_count"] == 1
    assert expired.export_status == "pending"
    assert expired.claim_token_hash is None
    assert exhausted.export_status == "failed"
    assert result["snapshot_writer_executed"] is False


def test_process_claimed_learning_snapshot_export_work_item_records_result_and_completes(monkeypatch) -> None:
    processed_at = datetime(2026, 5, 25, 12, 8, tzinfo=timezone.utc)
    claim_token = "claim-token"
    claim_token_hash = hashlib.sha256(claim_token.encode("utf-8")).hexdigest()
    row = GeneratedLearningSnapshotExportWorkItem(
        id=3,
        work_item_key="generated-learning-snapshot-export-work-item:claimed-process",
        manifest_id=1,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        export_kind="compact_learning_rows",
        export_status="claimed",
        priority_score=26,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="a" * 16,
        manifest_digest_prefix="b" * 16,
        content_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        worker_id="snapshot-worker-a",
        claim_token_hash=claim_token_hash,
        claim_token_hash_prefix=claim_token_hash[:16],
        claimed_at=processed_at - timedelta(minutes=2),
        claim_expires_at=processed_at + timedelta(minutes=5),
        last_heartbeat_at=processed_at - timedelta(minutes=1),
        completed_at=None,
        attempt_count=1,
        work_item_json={"raw_url": "https://private.example/secret"},
    )
    db = _LearningSnapshotManifestDb([row])
    service = GeneratedScriptRunService()
    storage = _FakeSnapshotExportStorage()
    monkeypatch.setattr(generated_runs_module, "build_artifact_storage", lambda: storage)

    result = service.process_claimed_learning_snapshot_export_work_item(
        db,
        work_item_id=3,
        worker_id="snapshot-worker-a",
        claim_token=claim_token,
        complete=True,
        now=processed_at,
    )

    assert result["profile"] == "delta-openlineage-inspired-generated-learning-snapshot-export-work-item-process-claimed-v1"
    assert result["process_result"] == "metadata_export_completed"
    assert result["result_record"]["record_result"] == "recorded"
    assert result["completion_record"]["completion_result"] == "completed"
    assert row.export_status == "completed"
    assert row.claim_token_hash is None
    result_rows = [added for added in db.added if isinstance(added, GeneratedLearningSnapshotExportResult)]
    assert len(result_rows) == 1
    assert result_rows[0].result_status == "completed"
    assert result_rows[0].row_count == 1000
    assert result_rows[0].byte_count == 4096
    assert result_rows[0].evidence_source == "compact_metadata_snapshot_export_processor"
    assert result_rows[0].artifact_storage_key.startswith("fake-storage://generated-learning-snapshot-exports/")
    assert result_rows[0].artifact_storage_key_hash_prefix
    assert result_rows[0].artifact_size_bytes > 0
    assert result_rows[0].artifact_content_type == "application/json"
    assert len(storage.writes) == 1
    artifact_payload = json.loads(next(iter(storage.writes.values())).decode("utf-8"))
    assert artifact_payload["profile"] == "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-v1"
    assert artifact_payload["row_count"] == 1000
    assert artifact_payload["raw_url_included"] is False
    assert result["snapshot_writer_executed"] is True
    assert result["result_record"]["result"]["artifact_record"]["artifact_storage_key_hash_prefix"]
    assert result["result_record"]["result"]["artifact_storage_key_hash_prefix"] == result_rows[0].artifact_storage_key_hash_prefix
    assert result["result_record"]["result"]["storage_key_returned"] is False
    assert result["execution_policy"]["compact_metadata_export_processed"] is True
    assert result["execution_policy"]["compact_snapshot_artifact_written"] is True
    assert result["execution_policy"]["raw_sample_bytes_read_by_endpoint"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert claim_token_hash not in dumped
    assert result_rows[0].artifact_storage_key not in dumped
    assert "fake-storage://" not in dumped
    assert "https://private.example" not in dumped
    assert "secret" not in dumped


def test_learning_snapshot_export_worker_tick_claims_processes_and_hides_raw_claim_token(monkeypatch) -> None:
    tick_at = datetime(2026, 5, 25, 12, 9, tzinfo=timezone.utc)
    row = GeneratedLearningSnapshotExportWorkItem(
        id=4,
        work_item_key="generated-learning-snapshot-export-work-item:pending-worker-tick",
        manifest_id=1,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        export_kind="compact_learning_rows",
        export_status="pending",
        priority_score=26,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="a" * 16,
        manifest_digest_prefix="b" * 16,
        content_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        worker_id=None,
        claim_token_hash=None,
        claim_token_hash_prefix=None,
        claimed_at=None,
        claim_expires_at=None,
        last_heartbeat_at=None,
        completed_at=None,
        attempt_count=0,
        work_item_json={"raw_url": "https://private.example/secret"},
    )
    row.created_at = tick_at - timedelta(minutes=5)
    db = _LearningSnapshotManifestDb([row])
    service = GeneratedScriptRunService()
    storage = _FakeSnapshotExportStorage()
    monkeypatch.setattr(generated_runs_module, "build_artifact_storage", lambda: storage)

    result = service.learning_snapshot_export_worker_tick(
        db,
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=120,
        complete=True,
        now=tick_at,
    )

    assert result["profile"] == "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1"
    assert result["worker_tick_result"] == "metadata_export_completed"
    assert result["claim_token_returned"] is False
    assert "claim_token" not in result["claim_result"]
    assert result["process_result"]["process_result"] == "metadata_export_completed"
    assert row.export_status == "completed"
    assert row.claim_token_hash is None
    result_rows = [added for added in db.added if isinstance(added, GeneratedLearningSnapshotExportResult)]
    assert len(result_rows) == 1
    assert result_rows[0].row_count == 1000
    assert result_rows[0].artifact_storage_key_hash_prefix
    assert len(storage.writes) == 1
    assert result["process_result"]["snapshot_writer_executed"] is True
    assert result["execution_policy"]["process_claimed_called"] is True
    assert result["execution_policy"]["raw_claim_token_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert '"claim_token":' not in dumped
    assert "https://private.example" not in dumped
    assert "secret" not in dumped


def test_learning_snapshot_export_worker_tick_returns_idle_without_claim_token() -> None:
    tick_at = datetime(2026, 5, 25, 12, 9, tzinfo=timezone.utc)
    service = GeneratedScriptRunService()

    result = service.learning_snapshot_export_worker_tick(
        _LearningSnapshotManifestDb([]),
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=120,
        now=tick_at,
    )

    assert result["worker_tick_result"] == "no_pending_work_item"
    assert result["claim_token_returned"] is False
    assert "claim_token" not in result["claim_result"]
    assert result["process_result"] is None
    assert result["execution_policy"]["process_claimed_called"] is False


def test_learning_snapshot_export_result_record_skips_removed_ledger_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    row = GeneratedLearningSnapshotExportWorkItem(
        id=3,
        work_item_key="generated-learning-snapshot-export-work-item:real-session-result",
        manifest_id=1,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        export_kind="compact_learning_rows",
        export_status="claimed",
        priority_score=26,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="manifest-writer-v1",
        manifest_run_key_hash_prefix="a" * 16,
        manifest_digest_prefix="b" * 16,
        content_digest_prefix="c" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        worker_id="snapshot-worker-a",
        claim_token_hash_prefix="e" * 16,
        work_item_json={"raw_url": "https://private.example/secret"},
    )

    result = generated_runs_module._record_learning_snapshot_export_result(
        db,
        row=row,
        worker_id="snapshot-worker-a",
        claim_token_hash_prefix="e" * 16,
        result_status="completed",
        artifact_digest_prefix="f" * 16,
        evidence_source="compact_metadata_snapshot_export_processor",
        result_summary={"raw_url": "https://private.example/secret", "row_count": 1000},
        artifact_record={"artifact_storage_key": "fake-storage://private/key.json"},
    )

    assert result["record_result"] == "not_persisted_removed_ledger"
    assert result["removed_table"] == "generated_learning_snapshot_export_results"
    assert result["removed_ledger_table_query"] is False
    assert result["result"] is None
    assert result["compact_snapshot_artifact_written"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert "https://private.example" not in dumped
    assert "fake-storage://" not in dumped
    db.close()


def test_learning_snapshot_export_result_profile_skips_removed_ledger_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    service = GeneratedScriptRunService()

    result = service.learning_snapshot_export_result_profile(
        db,
        limit=10,
        result_status="completed",
        snapshot_id="snapshot-20260525",
    )

    assert result["authoritative_learning_snapshot_export_result_ledger"] is False
    assert result["ledger_status"] == "skipped_removed_ledger"
    assert result["removed_table"] == "generated_learning_snapshot_export_results"
    assert result["removed_ledger_table_query"] is False
    assert result["result_count"] == 0
    assert result["result_status_counts"] == {"skipped_removed_ledger": 1}
    assert "snapshot-20260525" in json.dumps(result, sort_keys=True)
    db.close()


def test_learning_snapshot_export_artifact_fixity_skips_removed_ledger_for_real_sessions(monkeypatch) -> None:
    db = _real_sqlalchemy_session_with_forbidden_query(monkeypatch)
    service = GeneratedScriptRunService()

    profile = service.learning_snapshot_export_artifact_fixity_profile(
        db,
        limit=10,
        result_status="completed",
        snapshot_id="snapshot-20260525",
    )
    record = service.record_learning_snapshot_export_artifact_fixity(
        db,
        limit=10,
        result_status="completed",
        snapshot_id="snapshot-20260525",
    )

    assert profile["ledger_status"] == "skipped_removed_ledger"
    assert profile["removed_table"] == "generated_learning_snapshot_export_results"
    assert profile["removed_ledger_table_query"] is False
    assert profile["artifact_bytes_read_total"] == 0
    assert profile["artifact_verification_status_counts"] == {"skipped_removed_ledger": 1}
    assert record["record_status"] == "skipped_removed_ledger"
    assert record["removed_table"] == "generated_learning_snapshot_export_results"
    assert record["removed_ledger_table_query"] is False
    assert record["recorded_fixity_count"] == 0
    assert record["artifact_bytes_read_total"] == 0
    dumped = json.dumps({"profile": profile, "record": record}, sort_keys=True)
    assert "fake-storage://" not in dumped
    assert "https://private.example" not in dumped
    db.close()


def test_learning_snapshot_export_result_profile_returns_bounded_results() -> None:
    created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    rows = [
        GeneratedLearningSnapshotExportResult(
            id=1,
            result_key="generated-learning-snapshot-export-result:first",
            work_item_id=3,
            work_item_key_hash_prefix="a" * 16,
            snapshot_id="snapshot-20260525",
            export_window="window-20260525",
            shard_id=7,
            export_kind="compact_learning_rows",
            result_status="completed",
            row_count=1000,
            training_row_count=800,
            holdout_row_count=200,
            labeled_holdout_row_count=200,
            byte_count=4096,
            evidence_source="compact_metadata_snapshot_export_processor",
            artifact_digest_prefix="b" * 16,
            manifest_digest_prefix="c" * 16,
            worker_id_hash_prefix="d" * 16,
            claim_token_hash_prefix="e" * 16,
            result_json={},
        ),
        GeneratedLearningSnapshotExportResult(
            id=2,
            result_key="generated-learning-snapshot-export-result:second",
            work_item_id=4,
            work_item_key_hash_prefix="f" * 16,
            snapshot_id="snapshot-20260525",
            export_window="window-20260525",
            shard_id=8,
            export_kind="compact_learning_rows",
            result_status="failed",
            row_count=0,
            training_row_count=0,
            holdout_row_count=0,
            labeled_holdout_row_count=0,
            byte_count=0,
            evidence_source="compact_metadata_snapshot_export_processor",
            artifact_digest_prefix="1" * 16,
            manifest_digest_prefix="2" * 16,
            worker_id_hash_prefix="3" * 16,
            claim_token_hash_prefix="4" * 16,
            result_json={},
        ),
    ]
    for row in rows:
        row.created_at = created_at
    db = _LearningSnapshotManifestDb(rows)
    service = GeneratedScriptRunService()

    result = service.learning_snapshot_export_result_profile(db, limit=10, snapshot_id="snapshot-20260525")

    assert result["profile"] == "delta-openlineage-inspired-generated-learning-snapshot-export-result-profile-v1"
    assert result["authoritative_learning_snapshot_export_result_ledger"] is True
    assert result["result_count"] == 2
    assert result["result_status_counts"] == {"completed": 1, "failed": 1}
    assert result["total_row_count"] == 1000
    assert result["total_byte_count"] == 4096
    assert result["compact_snapshot_artifact_count"] == 0
    assert result["results"][0]["raw_text_returned"] is False
    assert "not_raw_sample_snapshot_writer" in result["limitations"]


def test_learning_snapshot_export_artifact_fixity_profile_verifies_compact_artifacts_without_raw_keys(
    monkeypatch,
) -> None:
    service = GeneratedScriptRunService()
    storage = _FakeSnapshotExportStorage()
    artifact_payload = {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-v1",
        "snapshot_id": "snapshot-20260525",
        "export_window": "window-20260525",
        "shard_id": 7,
        "export_kind": "compact_learning_rows",
        "result_status": "completed",
        "work_item_id": 3,
        "work_item_key_hash_prefix": "a" * 16,
        "manifest_run_key_hash_prefix": "b" * 16,
        "manifest_digest_prefix": "c" * 16,
        "content_digest_prefix": "d" * 16,
        "source_run_watermark": 902,
        "source_label_watermark": 17,
        "row_count": 1000,
        "training_row_count": 800,
        "holdout_row_count": 200,
        "labeled_holdout_row_count": 200,
        "declared_byte_count": 4096,
        "claim_token_hash_prefix": "e" * 16,
        "processed_at": "2026-05-25T12:08:00+00:00",
        "raw_url_included": False,
        "raw_text_included": False,
        "raw_field_values_included": False,
        "raw_script_source_included": False,
        "raw_prompt_included": False,
        "raw_completion_included": False,
    }
    payload_bytes = json.dumps(artifact_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    stored = storage.put_bytes(
        "generated-learning-snapshot-exports/snapshot-20260525/window-20260525/shard-000007/a.json",
        payload_bytes,
        content_type="application/json",
    )
    storage_key = stored.storage_key
    storage_key_hash_prefix = hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
    digest_prefix = hashlib.sha256(payload_bytes).hexdigest()[:16]
    monkeypatch.setattr(generated_runs_module, "build_artifact_storage", lambda: storage)
    rows = [
        GeneratedLearningSnapshotExportResult(
            id=1,
            result_key="generated-learning-snapshot-export-result:verified",
            work_item_id=3,
            work_item_key_hash_prefix="a" * 16,
            snapshot_id="snapshot-20260525",
            export_window="window-20260525",
            shard_id=7,
            export_kind="compact_learning_rows",
            result_status="completed",
            row_count=1000,
            training_row_count=800,
            holdout_row_count=200,
            labeled_holdout_row_count=200,
            byte_count=4096,
            evidence_source="compact_metadata_snapshot_export_processor",
            artifact_digest_prefix=digest_prefix,
            artifact_storage_key=storage_key,
            artifact_storage_key_hash_prefix=storage_key_hash_prefix,
            artifact_size_bytes=len(payload_bytes),
            artifact_content_type="application/json",
            manifest_digest_prefix="c" * 16,
            worker_id_hash_prefix="f" * 16,
            claim_token_hash_prefix="e" * 16,
            result_json={"artifact_record": {"profile": "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-write-v1"}},
        ),
        GeneratedLearningSnapshotExportResult(
            id=2,
            result_key="generated-learning-snapshot-export-result:digest-mismatch",
            work_item_id=4,
            work_item_key_hash_prefix="a" * 16,
            snapshot_id="snapshot-20260525",
            export_window="window-20260525",
            shard_id=7,
            export_kind="compact_learning_rows",
            result_status="completed",
            row_count=1000,
            training_row_count=800,
            holdout_row_count=200,
            labeled_holdout_row_count=200,
            byte_count=4096,
            evidence_source="compact_metadata_snapshot_export_processor",
            artifact_digest_prefix="0" * 16,
            artifact_storage_key=storage_key,
            artifact_storage_key_hash_prefix=storage_key_hash_prefix,
            artifact_size_bytes=len(payload_bytes),
            artifact_content_type="application/json",
            manifest_digest_prefix="c" * 16,
            worker_id_hash_prefix="f" * 16,
            claim_token_hash_prefix="e" * 16,
            result_json={"artifact_record": {"profile": "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-write-v1"}},
        ),
    ]
    for row in rows:
        row.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)

    result = service.learning_snapshot_export_artifact_fixity_profile(
        _LearningSnapshotManifestDb(rows),
        limit=10,
        snapshot_id="snapshot-20260525",
    )

    assert result["profile"] == "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-profile-v1"
    assert result["verified_artifact_count"] == 1
    assert result["artifact_verification_status_counts"] == {"digest_mismatch": 1, "verified": 1}
    assert result["artifact_bytes_read_total"] == len(payload_bytes) * 2
    assert result["artifact_profiles"][0]["storage_key_returned"] is False
    assert result["artifact_profiles"][0]["artifact_storage_key_hash_prefix"] == storage_key_hash_prefix
    assert result["artifact_profiles"][0]["verification_status"] == "verified"
    assert result["artifact_profiles"][1]["verification_status"] == "digest_mismatch"
    assert result["raw_sample_bytes_read"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert storage_key not in dumped
    assert "fake-storage://" not in dumped
    assert "https://example.test/private-raw-url" not in dumped
    assert "raw_payload" not in dumped


def test_record_learning_snapshot_export_artifact_fixity_persists_summary_without_raw_keys(monkeypatch) -> None:
    service = GeneratedScriptRunService()
    storage = _FakeSnapshotExportStorage()
    artifact_payload = {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-v1",
        "snapshot_id": "snapshot-20260525",
        "export_window": "window-20260525",
        "shard_id": 7,
        "export_kind": "compact_learning_rows",
        "result_status": "completed",
        "work_item_id": 3,
        "work_item_key_hash_prefix": "a" * 16,
        "manifest_run_key_hash_prefix": "b" * 16,
        "manifest_digest_prefix": "c" * 16,
        "content_digest_prefix": "d" * 16,
        "source_run_watermark": 902,
        "source_label_watermark": 17,
        "row_count": 1000,
        "training_row_count": 800,
        "holdout_row_count": 200,
        "labeled_holdout_row_count": 200,
        "declared_byte_count": 4096,
        "claim_token_hash_prefix": "e" * 16,
        "processed_at": "2026-05-25T12:08:00+00:00",
        "raw_url_included": False,
        "raw_text_included": False,
        "raw_field_values_included": False,
        "raw_script_source_included": False,
        "raw_prompt_included": False,
        "raw_completion_included": False,
    }
    payload_bytes = json.dumps(artifact_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    stored = storage.put_bytes(
        "generated-learning-snapshot-exports/snapshot-20260525/window-20260525/shard-000007/b.json",
        payload_bytes,
        content_type="application/json",
    )
    storage_key = stored.storage_key
    storage_key_hash_prefix = hashlib.sha256(storage_key.encode("utf-8")).hexdigest()[:16]
    digest_prefix = hashlib.sha256(payload_bytes).hexdigest()[:16]
    row = GeneratedLearningSnapshotExportResult(
        id=1,
        result_key="generated-learning-snapshot-export-result:fixity-record",
        work_item_id=3,
        work_item_key_hash_prefix="a" * 16,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        export_kind="compact_learning_rows",
        result_status="completed",
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=200,
        byte_count=4096,
        evidence_source="compact_metadata_snapshot_export_processor",
        artifact_digest_prefix=digest_prefix,
        artifact_storage_key=storage_key,
        artifact_storage_key_hash_prefix=storage_key_hash_prefix,
        artifact_size_bytes=len(payload_bytes),
        artifact_content_type="application/json",
        manifest_digest_prefix="c" * 16,
        worker_id_hash_prefix="f" * 16,
        claim_token_hash_prefix="e" * 16,
        result_json={"artifact_record": {"raw_url": "https://private.example/secret"}},
    )
    row.created_at = datetime(2026, 5, 25, tzinfo=timezone.utc)
    monkeypatch.setattr(generated_runs_module, "build_artifact_storage", lambda: storage)
    db = _LearningSnapshotManifestDb([row])

    result = service.record_learning_snapshot_export_artifact_fixity(
        db,
        limit=10,
        result_status="completed",
        snapshot_id="snapshot-20260525",
    )

    assert result["profile"] == "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-batch-v1"
    assert result["recorded_fixity_count"] == 1
    assert result["artifact_verification_status_counts"] == {"verified": 1}
    assert db.committed is True
    assert row.result_json["artifact_fixity"]["verification_status"] == "verified"
    assert row.result_json["artifact_fixity"]["artifact_storage_key_hash_prefix"] == storage_key_hash_prefix
    assert row.result_json["artifact_fixity"]["storage_key_returned"] is False
    dumped = json.dumps(result, sort_keys=True)
    assert storage_key not in dumped
    assert "fake-storage://" not in dumped
    assert "https://private.example" not in json.dumps(row.result_json["artifact_fixity"], sort_keys=True)


def test_generated_crawler_learning_export_capacity_plan_sizes_compact_training_evidence() -> None:
    service = GeneratedScriptRunService()

    result = service.learning_export_capacity_plan(
        expected_run_count=100_000_000,
        average_compact_row_bytes=768,
        learning_backlog_candidate_rate=0.08,
        validation_holdout_fraction=0.2,
        retained_export_window_count=6,
        shard_count=2048,
    )

    assert result == {
        "profile": "label-studio-mlflow-delta-inspired-generated-learning-export-capacity-plan-v1",
        "source": "generated_script_runs.compact_learning_export_capacity_plan",
        "export_model": "compact_generated_run_learning_jsonl_snapshots",
        "expected_run_count": 100_000_000,
        "average_compact_row_bytes": 768,
        "learning_backlog_candidate_rate": 0.08,
        "estimated_learning_candidate_row_count": 8_000_000,
        "validation_holdout_fraction": 0.2,
        "estimated_training_row_count": 6_400_000,
        "estimated_validation_row_count": 1_600_000,
        "retained_export_window_count": 6,
        "estimated_export_row_count": 48_000_000,
        "estimated_export_bytes": 36_864_000_000,
        "estimated_export_gibibytes": 34.332,
        "sharding": {
            "shard_count": 2048,
            "partition_key": "script_id_hash_plus_export_window",
            "estimated_rows_per_shard": 23_438,
            "estimated_bytes_per_shard": 18_000_384,
            "estimated_mibibytes_per_shard": 17.167,
        },
        "compact_row_shape": {
            "keys": ["script_id", "run_id", "export_window", "evidence_schema_version"],
            "features": [
                "acceptance_status",
                "learning_priority",
                "learning_signals",
                "recommended_focus",
                "quality_counters",
                "saved_information_rates",
                "runtime_failure_buckets",
                "selector_drift_buckets",
            ],
            "labels": ["human_review_label", "promotion_decision", "repair_outcome_bucket"],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_script_source_persisted": False,
            "raw_prompt_persisted": False,
        },
        "export_boundaries": {
            "snapshot_format": "jsonl_or_parquet_compact_rows",
            "holdout_policy": "deterministic_script_id_run_id_bucket",
            "consumer": "manual_model_or_spec_improvement_review",
            "activation_gate": "manual_review_required",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_export_job",
            "not_training_job",
            "not_model_registry",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def test_generated_crawler_learning_export_capacity_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_run_count": 0},
        {"average_compact_row_bytes": 0},
        {"learning_backlog_candidate_rate": 0},
        {"learning_backlog_candidate_rate": 1.1},
        {"validation_holdout_fraction": -0.1},
        {"validation_holdout_fraction": 1},
        {"retained_export_window_count": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.learning_export_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_crawler_saved_field_coverage_plan_sizes_compact_field_evidence() -> None:
    service = GeneratedScriptRunService()

    result = service.saved_field_coverage_plan(
        expected_run_count=100_000_000,
        average_declared_field_count=12,
        observed_field_coverage_rate=0.65,
        average_field_evidence_row_bytes=96,
        retained_evidence_window_count=8,
        shard_count=2048,
    )

    assert result == {
        "profile": "singer-great-expectations-inspired-generated-saved-field-coverage-plan-v1",
        "source": "generated_script_runs.saved_field_coverage_plan",
        "coverage_model": "compact_saved_field_presence_and_quality_evidence",
        "expected_run_count": 100_000_000,
        "average_declared_field_count": 12,
        "observed_field_coverage_rate": 0.65,
        "estimated_declared_field_observation_count": 1_200_000_000,
        "estimated_observed_field_evidence_count": 780_000_000,
        "estimated_missing_field_evidence_count": 420_000_000,
        "retained_evidence_window_count": 8,
        "estimated_retained_field_evidence_row_count": 6_240_000_000,
        "average_field_evidence_row_bytes": 96,
        "estimated_retained_field_evidence_bytes": 599_040_000_000,
        "estimated_retained_field_evidence_tebibytes": 0.545,
        "sharding": {
            "shard_count": 2048,
            "partition_key": "script_id_hash_plus_field_name_hash_plus_evidence_window",
            "estimated_rows_per_shard": 3_046_875,
            "estimated_bytes_per_shard": 292_500_000,
            "estimated_mibibytes_per_shard": 278.95,
        },
        "field_evidence_row_shape": {
            "keys": ["script_id", "field_name_hash", "evidence_window", "schema_version"],
            "values": [
                "presence_count",
                "missing_count",
                "non_empty_count",
                "validation_failure_count",
                "template_noise_bucket",
                "saved_record_count_bucket",
            ],
            "raw_url_persisted": False,
            "raw_field_value_persisted": False,
            "raw_text_persisted": False,
            "raw_script_source_persisted": False,
        },
        "coverage_boundaries": {
            "evidence_source": "saved_information_summary_and_schema_validation_field_summary",
            "quality_gate": "manual_review_before_spec_or_script_promotion",
            "missing_field_policy": "aggregate_field_presence_gap_without_raw_values",
            "learning_sink": "compact_learning_export_snapshots",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_field_store",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def test_generated_crawler_saved_field_coverage_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_run_count": 0},
        {"average_declared_field_count": 0},
        {"observed_field_coverage_rate": -0.1},
        {"observed_field_coverage_rate": 1.1},
        {"average_field_evidence_row_bytes": 0},
        {"retained_evidence_window_count": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.saved_field_coverage_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_crawler_content_near_duplicate_index_plan_sizes_compact_lsh_signature_index() -> None:
    service = GeneratedScriptRunService()

    result = service.content_near_duplicate_index_plan(
        expected_saved_record_count=1_000_000_000,
        retained_signature_window_count=4,
        minhash_permutation_count=128,
        minhash_hash_bytes=8,
        average_signature_metadata_bytes=128,
        lsh_band_count=32,
        average_lsh_bucket_entry_bytes=48,
        candidate_pair_rate=0.08,
        average_candidate_pair_row_bytes=96,
        shard_count=4096,
        target_lsh_entries_per_shard=50_000_000,
    )

    assert result == {
        "profile": "datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1",
        "source": "generated_script_runs.content_near_duplicate_index_plan",
        "dedupe_model": "compact_minhash_lsh_saved_content_signature_index",
        "external_references": [
            "datasketch_minhash_lsh",
            "text_dedup_minhash_lsh",
            "datatrove_large_scale_text_deduplication",
        ],
        "expected_saved_record_count": 1_000_000_000,
        "retained_signature_window_count": 4,
        "minhash_permutation_count": 128,
        "minhash_hash_bytes": 8,
        "minhash_rows_per_band": 4,
        "average_signature_metadata_bytes": 128,
        "estimated_signature_row_count": 4_000_000_000,
        "estimated_signature_row_bytes": 1152,
        "estimated_signature_bytes": 4_608_000_000_000,
        "lsh_band_count": 32,
        "estimated_lsh_bucket_entry_count": 128_000_000_000,
        "average_lsh_bucket_entry_bytes": 48,
        "estimated_lsh_bucket_bytes": 6_144_000_000_000,
        "candidate_pair_rate": 0.08,
        "estimated_candidate_pair_count": 320_000_000,
        "average_candidate_pair_row_bytes": 96,
        "estimated_candidate_pair_bytes": 30_720_000_000,
        "estimated_total_bytes": 10_782_720_000_000,
        "estimated_total_gibibytes": 10042.191,
        "estimated_total_tebibytes": 9.807,
        "sharding": {
            "shard_count": 4096,
            "partition_key": "site_hash_plus_content_signature_window_plus_lsh_band",
            "estimated_signature_rows_per_shard": 976_563,
            "estimated_lsh_bucket_entries_per_shard": 31_250_000,
            "estimated_candidate_pairs_per_shard": 78_125,
            "estimated_bytes_per_shard": 2_632_500_000,
            "estimated_gibibytes_per_shard": 2.452,
            "target_lsh_entries_per_shard": 50_000_000,
            "index_pressure": {"status": "bounded", "reason": "estimated_lsh_entries_within_target"},
        },
        "signature_row_shape": {
            "keys": ["site_id", "content_signature_window", "record_identity_digest"],
            "values": [
                "minhash_signature_bytes",
                "useful_text_digest_prefix",
                "script_id",
                "generated_spec_version",
                "template_noise_bucket",
                "saved_field_coverage_bucket",
                "language_bucket",
                "content_length_bucket",
            ],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
            "raw_script_source_persisted": False,
        },
        "lsh_bucket_entry_shape": {
            "keys": ["lsh_band_id", "band_hash_prefix", "content_signature_window", "site_hash"],
            "values": [
                "record_identity_digest",
                "signature_digest_prefix",
                "script_id",
                "quality_gate_status_bucket",
            ],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
        },
        "candidate_pair_row_shape": {
            "keys": ["content_signature_window", "site_hash", "candidate_pair_digest"],
            "values": [
                "left_record_identity_digest",
                "right_record_identity_digest",
                "estimated_jaccard_bucket",
                "shared_band_count_bucket",
                "review_action_bucket",
            ],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_field_value_persisted": False,
        },
        "dedupe_boundaries": {
            "signature_source": "saved_information_summary_useful_text_digest_and_readability_signal",
            "index_strategy": "minhash_lsh_candidate_generation_before_manual_storage_policy_activation",
            "review_sink": "generated_learning_backlog_and_promotion_readiness_profile",
            "storage_skip_policy": "manual_strategy_descriptor_required_before_runtime_skip",
            "template_noise_policy": "near_duplicate_evidence_never_replaces_schema_validation_or_topic_relevance",
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_minhash_index",
            "not_runtime_lsh_query",
            "not_storage_skip_decision",
            "not_payload_delete_decision",
            "not_exact_content_hash",
            "not_training_job",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def test_generated_crawler_content_near_duplicate_index_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_saved_record_count": 0},
        {"retained_signature_window_count": 0},
        {"minhash_permutation_count": 0},
        {"minhash_hash_bytes": 0},
        {"average_signature_metadata_bytes": -1},
        {"lsh_band_count": 0},
        {"minhash_permutation_count": 127, "lsh_band_count": 32},
        {"average_lsh_bucket_entry_bytes": 0},
        {"candidate_pair_rate": -0.1},
        {"candidate_pair_rate": 1.1},
        {"average_candidate_pair_row_bytes": 0},
        {"shard_count": 0},
        {"target_lsh_entries_per_shard": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.content_near_duplicate_index_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_saved_information_yield_plan_estimates_storage_saved_by_ai_extraction() -> None:
    service = GeneratedScriptRunService()

    result = service.saved_information_yield_plan(
        expected_capture_count=1_000_000,
        baseline_extracted_bytes_per_capture=3_072,
        ai_extracted_bytes_per_capture=512,
        ai_script_coverage_rate=0.6,
        expected_script_count=100,
        per_script_template_signature_bytes=2_048,
        saved_record_index_row_bytes=96,
        shard_count=32,
    )

    assert result["profile"] == "extruct-trafilatura-inspired-generated-saved-information-yield-plan-v1"
    assert result["source"] == "generated_script_runs.saved_information_yield_plan"
    assert result["yield_model"] == (
        "ai_per_site_script_saves_typed_useful_fields_plus_template_signature_versus_full_readable_text_baseline"
    )
    assert "extruct_embedded_metadata" in result["external_references"]
    assert "trafilatura_main_content_extraction" in result["external_references"]
    assert result["expected_capture_count"] == 1_000_000

    baseline = result["baseline"]
    assert baseline["extracted_bytes_per_capture"] == 3_072
    assert baseline["total_bytes"] == 3_072_000_000

    ai = result["ai_extraction"]
    assert ai["extracted_bytes_per_capture"] == 512
    assert ai["script_coverage_rate"] == 0.6
    assert ai["ai_covered_capture_count"] == 600_000
    assert ai["fallback_capture_count"] == 400_000
    assert ai["ai_covered_total_bytes"] == 307_200_000
    assert ai["fallback_total_bytes"] == 1_228_800_000

    template = result["template_signature"]
    assert template["expected_script_count"] == 100
    assert template["per_script_template_signature_bytes"] == 2_048
    assert template["ai_captures_per_script"] == 6_000
    assert template["total_bytes"] == 204_800
    assert template["stored_once_per_script"] is True

    saved_index = result["saved_record_index"]
    assert saved_index["row_count"] == 1_000_000
    assert saved_index["row_bytes"] == 96
    assert saved_index["total_bytes"] == 96_000_000
    assert saved_index["raw_url_persisted"] is False
    assert "capture_id" in saved_index["row_shape"]
    assert "script_id" in saved_index["row_shape"]

    assert result["ai_pipeline_total_bytes"] == 307_200_000 + 1_228_800_000 + 204_800 + 96_000_000
    assert result["estimated_storage_bytes_saved"] == (
        3_072_000_000 - result["ai_pipeline_total_bytes"]
    )
    assert result["estimated_savings_rate_vs_baseline"] > 0
    assert result["estimated_savings_rate_vs_baseline"] < 1

    contract = result["saved_record_acceptance_contract"]
    assert contract["ai_extraction_does_not_remove_warc_raw_response_evidence"] is True
    assert contract["template_signature_used_to_detect_template_only_pages_and_skip_per_capture_template_save"] is True
    assert contract["fallback_when_ai_script_rejected_or_low_confidence"] == "save_readable_text_baseline"

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "script_id_plus_capture_day_hash"
    assert sharding["ai_pipeline_bytes_per_shard"] > 0

    complement = result["complement_with"]
    assert complement["tier_readiness_plan"].startswith("tier_b_evidence_kinds_include")
    assert complement["payload_chunk_dedupe_capacity_plan"].endswith("not_to_raw_warc_payload")

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_extractor" in limitations
    assert "not_template_signature_trainer" in limitations
    assert "not_storage_skip_decision" in limitations
    assert "not_warc_writer" in limitations
    assert "not_replacement_for_warc_raw_response" in limitations
    assert "not_replacement_for_readable_text_extraction" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_field_values_not_returned" in limitations


def test_generated_saved_information_yield_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_capture_count": 0},
        {"baseline_extracted_bytes_per_capture": 0},
        {"ai_extracted_bytes_per_capture": 0},
        {"ai_extracted_bytes_per_capture": 5000, "baseline_extracted_bytes_per_capture": 3000},
        {"ai_script_coverage_rate": -0.1},
        {"ai_script_coverage_rate": 1.5},
        {"expected_script_count": 0},
        {"per_script_template_signature_bytes": -1},
        {"saved_record_index_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.saved_information_yield_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_extraction_schema_migration_plan_sizes_version_tagged_records_and_lineage() -> None:
    service = GeneratedScriptRunService()

    result = service.extraction_schema_migration_plan(
        expected_script_count=100,
        average_schema_versions_per_script=3,
        saved_records_per_script_version=1_000_000,
        baseline_re_extraction_bytes_per_record=1_024,
        schema_lineage_row_bytes=192,
        migrated_records_rate=0.6,
        shard_count=32,
    )

    assert result["profile"] == "airbyte-singer-inspired-generated-extraction-schema-migration-plan-v1"
    assert result["source"] == "generated_script_runs.extraction_schema_migration_plan"
    assert result["migration_model"] == (
        "version_tagged_saved_records_with_reviewer_approved_re_extraction_from_raw_warc"
    )
    assert "airbyte_schema_change_handling" in result["external_references"]
    assert "singer_schema_record_versioning" in result["external_references"]
    assert result["expected_script_count"] == 100
    assert result["average_schema_versions_per_script"] == 3
    assert result["total_schema_version_count"] == 300

    saved = result["saved_records"]
    assert saved["saved_records_per_script_version"] == 1_000_000
    assert saved["total_saved_records"] == 300_000_000
    assert saved["saved_records_under_latest_version"] == 100_000_000
    assert saved["saved_records_under_prior_versions"] == 200_000_000
    assert saved["re_extracted_records_under_new_schema"] == 120_000_000
    assert saved["awaiting_migration_records"] == 80_000_000
    assert saved["migrated_records_rate"] == 0.6

    lineage = result["schema_lineage"]
    assert lineage["row_count"] == 300
    assert lineage["row_bytes"] == 192
    assert lineage["total_bytes"] == 57_600
    assert "script_id" in lineage["row_shape"]
    assert "extraction_schema_version" in lineage["row_shape"]
    assert "parent_extraction_schema_version" in lineage["row_shape"]
    assert lineage["raw_url_persisted"] is False
    assert lineage["raw_field_value_persisted"] is False

    re_extract = result["migration_re_extraction"]
    assert re_extract["baseline_bytes_per_record"] == 1_024
    assert re_extract["compute_bytes"] == 122_880_000_000
    assert re_extract["trigger"] == "reviewer_approved_promotion_of_new_extraction_schema_version"
    assert re_extract["source_evidence"] == "raw_warc_response_or_capture_artifact"
    assert re_extract["no_runtime_re_extraction_on_search_request"] is True

    contract = result["migration_contract"]
    assert contract["saved_records_under_prior_versions_preserved_for_audit"] is True
    assert contract["search_index_version_tagged_per_saved_record"] is True
    assert contract["rollback_to_prior_schema_version_supported"] is True
    assert contract["rollback_keeps_re_extracted_records_under_their_own_version"] is True
    assert contract["no_destructive_overwrite_of_prior_records"] is True
    assert contract["reviewer_required_for_promotion_and_rollback"] is True

    complement = result["complement_with"]
    assert complement["saved_information_yield_plan"].startswith(
        "yield_plan_estimates_per_capture_extraction_cost"
    )
    assert complement["tier_readiness_plan"].startswith(
        "tier_a_structured_field_rows_carry_typed_extraction_schema_lineage"
    )

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "script_id_plus_extraction_schema_version_hash"
    assert sharding["schema_versions_per_shard"] > 0

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_re_extractor" in limitations
    assert "not_runtime_warc_reader" in limitations
    assert "not_search_reindexer" in limitations
    assert "not_script_promotion_decision" in limitations
    assert "not_script_rollback_decision" in limitations
    assert "not_schema_lineage_writer" in limitations
    assert "not_replacement_for_capture_manifest" in limitations
    assert "not_replacement_for_warc_raw_response" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_field_values_not_returned" in limitations
    assert "raw_schema_definitions_not_returned" in limitations


def test_generated_extraction_schema_migration_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_script_count": 0},
        {"average_schema_versions_per_script": 0},
        {"saved_records_per_script_version": 0},
        {"baseline_re_extraction_bytes_per_record": 0},
        {"schema_lineage_row_bytes": 0},
        {"migrated_records_rate": -0.1},
        {"migrated_records_rate": 1.5},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.extraction_schema_migration_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_accuracy_improvement_tracking_plan_sizes_per_version_history_and_benchmark_fixtures() -> None:
    service = GeneratedScriptRunService()

    result = service.accuracy_improvement_tracking_plan(
        expected_script_count=100,
        expected_versions_per_year=4,
        project_horizon_years=5,
        benchmark_sample_size_per_version=100,
        accuracy_metric_count=5,
        accuracy_history_row_bytes=96,
        regression_alert_row_bytes=160,
        benchmark_fixture_bytes_per_url=16_384,
        shard_count=32,
    )

    assert result["profile"] == (
        "webarena-great-expectations-inspired-generated-accuracy-improvement-tracking-plan-v1"
    )
    assert result["source"] == "generated_script_runs.accuracy_improvement_tracking_plan"
    assert result["tracking_model"] == (
        "per_script_version_benchmark_accuracy_metric_history_with_monotone_promotion_gate"
    )
    assert "webarena_task_level_benchmark" in result["external_references"]
    assert "great_expectations_validation_outcome" in result["external_references"]
    assert result["expected_script_count"] == 100
    assert result["expected_versions_per_year"] == 4
    assert result["project_horizon_years"] == 5
    assert result["total_versions"] == 2000
    assert result["accuracy_metric_count"] == 5
    assert "field_fill_rate" in result["accuracy_metric_kinds"]
    assert "schema_validation_pass_rate" in result["accuracy_metric_kinds"]
    assert "provenance_coverage_rate" in result["accuracy_metric_kinds"]
    assert "confidence_above_threshold_rate" in result["accuracy_metric_kinds"]
    assert "false_positive_estimate_rate" in result["accuracy_metric_kinds"]

    history = result["accuracy_history"]
    assert history["row_count"] == 10_000
    assert history["row_bytes"] == 96
    assert history["total_bytes"] == 960_000
    assert "metric_kind" in history["row_shape"]
    assert "metric_value_bucket" in history["row_shape"]
    assert "benchmark_fixture_version" in history["row_shape"]
    assert history["raw_url_persisted"] is False
    assert history["raw_field_value_persisted"] is False

    alerts = result["regression_alerts"]
    assert alerts["expected_alert_rate_of_total_versions"] == 0.05
    assert alerts["row_count"] == 100
    assert alerts["row_bytes"] == 160
    assert alerts["total_bytes"] == 16_000
    assert "regressed_metric_kind" in alerts["row_shape"]
    assert "regression_delta_bucket" in alerts["row_shape"]
    assert "alert_status" in alerts["row_shape"]
    assert "reviewer_approved_promotion_anyway" in alerts["alert_status_terminal_states"]
    assert "reviewer_blocked_promotion" in alerts["alert_status_terminal_states"]
    assert "auto_blocked_promotion_pending_review" in alerts["alert_status_terminal_states"]

    fixtures = result["benchmark_fixtures"]
    assert fixtures["sample_size_per_version"] == 100
    assert fixtures["fixture_url_count"] == 200_000
    assert fixtures["bytes_per_url"] == 16_384
    assert fixtures["total_bytes"] == 200_000 * 16_384
    assert fixtures["fixture_kind"] == "frozen_capture_id_set_with_expected_field_payload_digest"
    assert fixtures["rotation_policy"] == "append_only_per_version_no_destructive_rewrite"
    assert fixtures["raw_url_persisted"] is False

    contract = result["accuracy_improvement_contract"]
    assert contract["monotone_promotion_gate"].startswith(
        "promote_v_n_plus_1_only_if_no_required_metric_regresses"
    )
    assert contract["reviewer_can_override_monotone_gate_with_recorded_reason"] is True
    assert contract["rollback_to_prior_version_keeps_its_own_accuracy_history"] is True
    assert contract["no_destructive_overwrite_of_accuracy_history"] is True
    assert contract["benchmark_fixture_is_version_pinned"] is True
    assert contract["false_positive_estimate_uses_reviewer_label_or_provenance_failure"] is True

    complement = result["complement_with"]
    assert complement["extraction_schema_migration_plan"].startswith(
        "schema_migration_plan_governs_storage_of_records_under_old_schema"
    )
    assert complement["saved_information_yield_plan"].startswith(
        "accuracy_improvement_drives_higher_typed_field_yield"
    )
    assert complement["usefulness_pressure_profile"].startswith(
        "usefulness_pressure_profile_reports_runtime_signals_per_run"
    )

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "script_id_plus_extraction_schema_version_hash"

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_benchmark_executor" in limitations
    assert "not_runtime_metric_writer" in limitations
    assert "not_runtime_alert_writer" in limitations
    assert "not_runtime_promotion_gate" in limitations
    assert "not_runtime_rollback_decision" in limitations
    assert "not_replacement_for_evaluation_repair_loop" in limitations
    assert "not_replacement_for_usefulness_pressure_profile" in limitations
    assert "not_reviewer_workflow_executor" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_field_values_not_returned" in limitations
    assert "raw_metric_thresholds_not_returned" in limitations


def test_generated_accuracy_improvement_tracking_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_script_count": 0},
        {"expected_versions_per_year": 0},
        {"project_horizon_years": 0},
        {"benchmark_sample_size_per_version": 0},
        {"accuracy_metric_count": 0},
        {"accuracy_history_row_bytes": 0},
        {"regression_alert_row_bytes": 0},
        {"benchmark_fixture_bytes_per_url": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.accuracy_improvement_tracking_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_provenance_audit_ledger_plan_sizes_append_only_run_ledger_and_indices() -> None:
    service = GeneratedScriptRunService()

    result = service.provenance_audit_ledger_plan(
        expected_script_count=100,
        expected_runs_per_script_per_year=12,
        project_horizon_years=5,
        provenance_row_bytes=256,
        prompt_artifact_row_bytes=128,
        model_version_registry_row_bytes=256,
        expected_distinct_prompt_artifacts_per_script=4,
        expected_distinct_model_versions=20,
        shard_count=32,
    )

    assert result["profile"] == "openlineage-archivematica-inspired-generated-provenance-audit-ledger-plan-v1"
    assert result["source"] == "generated_script_runs.provenance_audit_ledger_plan"
    assert result["ledger_model"] == (
        "append_only_provenance_run_ledger_plus_prompt_artifact_index_plus_model_version_registry"
    )
    assert "openlineage_run_dataset_lineage" in result["external_references"]
    assert "archivematica_premis_event_agent_metadata" in result["external_references"]
    assert "mlflow_model_registry_versioned_models" in result["external_references"]
    assert result["expected_script_count"] == 100
    assert result["expected_runs_per_script_per_year"] == 12
    assert result["project_horizon_years"] == 5
    assert result["total_runs"] == 6000

    provenance = result["provenance_ledger"]
    assert provenance["row_count"] == 6000
    assert provenance["row_bytes"] == 256
    assert provenance["total_bytes"] == 1_536_000
    assert "run_id" in provenance["row_shape"]
    assert "extraction_schema_version" in provenance["row_shape"]
    assert "prompt_artifact_digest_prefix" in provenance["row_shape"]
    assert "model_version_id" in provenance["row_shape"]
    assert "reviewer_id" in provenance["row_shape"]
    assert "approval_status" in provenance["row_shape"]
    assert provenance["append_only"] is True
    assert provenance["raw_prompt_persisted"] is False
    assert provenance["raw_completion_persisted"] is False
    assert provenance["raw_script_source_persisted"] is False
    assert provenance["raw_url_persisted"] is False

    prompt_index = result["prompt_artifact_index"]
    assert prompt_index["row_count"] == 400
    assert prompt_index["row_bytes"] == 128
    assert prompt_index["total_bytes"] == 51_200
    assert "prompt_artifact_digest" in prompt_index["row_shape"]
    assert "prompt_template_version" in prompt_index["row_shape"]
    assert prompt_index["artifact_storage_strategy"] == (
        "off_database_object_keyed_by_digest_referenced_from_provenance_ledger"
    )

    registry = result["model_version_registry"]
    assert registry["row_count"] == 20
    assert registry["row_bytes"] == 256
    assert registry["total_bytes"] == 5120
    assert "model_version_id" in registry["row_shape"]
    assert "model_provider" in registry["row_shape"]
    assert "deprecated_at" in registry["row_shape"]
    assert registry["registry_kind"] == "append_only_versioned_no_destructive_removal"

    contract = result["audit_ledger_contract"]
    assert contract["append_only_no_destructive_overwrite"] is True
    assert contract["every_run_writes_a_row_before_emitting_any_saved_record"] is True
    assert "trial_accepted" in contract["approval_status_terminal_states"]
    assert "promoted" in contract["approval_status_terminal_states"]
    assert "rolled_back" in contract["approval_status_terminal_states"]
    assert contract["saved_records_link_to_provenance_via_run_id_and_extraction_schema_version"] is True
    assert contract["reviewer_approval_signs_the_provenance_row_at_promotion_time"] is True
    assert contract["model_version_registry_is_required_before_any_run_references_a_version"] is True
    assert contract["deletion_of_provenance_row_is_NOT_supported_without_legal_workflow"] is True

    complement = result["complement_with"]
    assert complement["extraction_schema_migration_plan"].startswith(
        "provenance_run_links_a_saved_record_to_the_extraction_schema_version"
    )
    assert complement["accuracy_improvement_tracking_plan"].startswith(
        "accuracy_history_rows_reference_provenance_run_id"
    )
    assert complement["saved_information_yield_plan"].startswith(
        "saved_record_index_row_carries_provenance_run_id"
    )

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "script_id_plus_run_day_hash"

    assert result["estimated_total_bytes"] == 1_536_000 + 51_200 + 5120

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "contract_plan_only" in limitations
    assert "not_runtime_ledger_writer" in limitations
    assert "not_runtime_prompt_artifact_writer" in limitations
    assert "not_runtime_model_version_registry_writer" in limitations
    assert "not_reviewer_workflow_executor" in limitations
    assert "not_legal_deletion_workflow" in limitations
    assert "raw_prompts_not_returned" in limitations
    assert "raw_completions_not_returned" in limitations
    assert "raw_script_source_not_returned" in limitations
    assert "raw_urls_not_returned" in limitations


def test_generated_provenance_audit_ledger_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_script_count": 0},
        {"expected_runs_per_script_per_year": 0},
        {"project_horizon_years": 0},
        {"provenance_row_bytes": 0},
        {"prompt_artifact_row_bytes": 0},
        {"model_version_registry_row_bytes": 0},
        {"expected_distinct_prompt_artifacts_per_script": 0},
        {"expected_distinct_model_versions": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.provenance_audit_ledger_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_user_topic_intent_ledger_plan_ties_intent_to_topic_profile_script_schedule_provenance_accuracy() -> None:
    service = GeneratedScriptRunService()

    result = service.user_topic_intent_ledger_plan(
        expected_user_topic_intent_count=1_000,
        expected_pivot_sites_per_intent=5,
        average_intent_row_bytes=256,
        average_topic_profile_row_bytes=512,
        average_intent_state_transition_row_bytes=96,
        expected_intent_state_transitions_per_intent=6,
        expected_active_intent_ratio=0.4,
        project_horizon_years=5,
        shard_count=32,
    )

    assert result["profile"] == "hyphe-label-studio-inspired-generated-user-topic-intent-ledger-plan-v1"
    assert result["source"] == "generated_script_runs.user_topic_intent_ledger_plan"
    assert result["ledger_model"] == (
        "append_only_user_topic_intent_ledger_linking_topic_profile_to_generated_script_to_recurring_schedule_to_provenance_audit_to_accuracy_history"
    )
    assert "hyphe_human_in_the_loop_corpus_construction" in result["external_references"]
    assert "label_studio_review_task_export" in result["external_references"]
    assert result["expected_user_topic_intent_count"] == 1_000
    assert result["expected_pivot_sites_per_intent"] == 5

    intent = result["user_topic_intent_ledger"]
    assert intent["row_count"] == 1_000
    assert intent["row_bytes"] == 256
    assert intent["total_bytes"] == 256_000
    assert "intent_id" in intent["row_shape"]
    assert "user_id" in intent["row_shape"]
    assert "topic_profile_id" in intent["row_shape"]
    assert "active_recurring_schedule_id" in intent["row_shape"]
    assert "generated_script_id_set_digest" in intent["row_shape"]
    assert "current_state" in intent["row_shape"]
    assert intent["append_only"] is True
    assert intent["raw_user_id_persisted"] is False
    assert intent["raw_topic_label_persisted"] is False
    assert intent["raw_pivot_site_url_persisted"] is False

    profile = result["topic_profile_index"]
    assert profile["row_count"] == 1_000
    assert profile["row_bytes"] == 512
    assert profile["total_bytes"] == 512_000
    assert "topic_profile_id" in profile["row_shape"]
    assert "topic_label_bucket" in profile["row_shape"]
    assert "scorer_version_id" in profile["row_shape"]
    assert profile["raw_term_strings_persisted"] is False

    transitions = result["intent_state_transition_log"]
    assert transitions["row_count"] == 6_000
    assert transitions["row_bytes"] == 96
    assert transitions["total_bytes"] == 576_000
    assert "from_state" in transitions["row_shape"]
    assert "to_state" in transitions["row_shape"]
    assert "reviewer_id" in transitions["row_shape"]
    assert "draft" in transitions["intent_state_terminal_states"]
    assert "approved" in transitions["intent_state_terminal_states"]
    assert "generating" in transitions["intent_state_terminal_states"]
    assert "running" in transitions["intent_state_terminal_states"]
    assert "paused" in transitions["intent_state_terminal_states"]
    assert "retired" in transitions["intent_state_terminal_states"]

    pivot = result["pivot_site_summary"]
    assert pivot["total_pivot_site_count"] == 5_000
    assert pivot["active_intent_count"] == 400
    assert pivot["active_intent_ratio"] == 0.4

    contract = result["user_topic_intent_contract"]
    assert contract["append_only_no_destructive_overwrite"] is True
    assert contract["intent_links_to_topic_profile_id_required_before_generating_state"] is True
    assert contract["intent_transition_to_running_requires_reviewer_approval"] is True
    assert contract["intent_retire_pauses_recurring_schedule_but_preserves_provenance_and_accuracy_history"] is True
    assert contract["user_id_and_topic_label_persisted_as_bucket_or_digest_only_not_raw_for_review_privacy"] is True
    assert contract["pivot_site_id_set_persisted_as_digest_for_audit_not_raw_url_list"] is True
    assert contract["operator_can_clone_intent_to_a_new_intent_id_for_topic_drift_without_destructive_overwrite"] is True
    assert contract["no_runtime_intent_state_transition_taken_by_this_plan"] is True

    complement = result["complement_with"]
    assert complement["provenance_audit_ledger_plan"].startswith(
        "every_intent_transition_to_running_must_reference"
    )
    assert complement["accuracy_improvement_tracking_plan"].startswith(
        "intent_running_state_must_have_at_least_one_active_accuracy_history_row"
    )
    assert complement["topic_velocity_recrawl_plan"].startswith(
        "intent_topic_velocity_band_is_one_input_to_pivot_site_recrawl_interval"
    )
    assert complement["recurring_schedule_capacity_plan"].startswith(
        "intent_running_state_owns_an_active_recurring_schedule_id"
    )
    assert complement["frontier_exploration_bandit_plan"].startswith(
        "logged_bandit_context_can_include_intent_id"
    )

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "user_id_hash_prefix"

    assert result["estimated_total_bytes"] == 256_000 + 512_000 + 576_000

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_intent_ledger_writer" in limitations
    assert "not_runtime_topic_profile_writer" in limitations
    assert "not_runtime_intent_state_transition_executor" in limitations
    assert "not_runtime_generated_script_creator" in limitations
    assert "not_runtime_recurring_schedule_creator" in limitations
    assert "not_reviewer_workflow_executor" in limitations
    assert "not_topic_drift_detector" in limitations
    assert "not_replacement_for_topic_review" in limitations
    assert "raw_user_id_not_returned" in limitations
    assert "raw_topic_label_not_returned" in limitations
    assert "raw_pivot_site_urls_not_returned" in limitations


def test_generated_user_topic_intent_ledger_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_user_topic_intent_count": 0},
        {"expected_pivot_sites_per_intent": 0},
        {"average_intent_row_bytes": 0},
        {"average_topic_profile_row_bytes": 0},
        {"average_intent_state_transition_row_bytes": 0},
        {"expected_intent_state_transitions_per_intent": 0},
        {"expected_active_intent_ratio": -0.1},
        {"expected_active_intent_ratio": 1.5},
        {"project_horizon_years": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.user_topic_intent_ledger_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_spec_compilation_readiness_plan_sizes_quartet_capability_grants_and_adapter_cache() -> None:
    service = GeneratedScriptRunService()

    result = service.spec_compilation_readiness_plan(
        expected_script_count=100,
        expected_active_spec_versions_per_script=2,
        average_site_profile_row_bytes=512,
        average_route_spec_row_bytes=192,
        average_extraction_spec_row_bytes=384,
        average_action_plan_row_bytes=192,
        average_capability_grant_row_bytes=96,
        average_compiled_adapter_cache_bytes_per_version=32_768,
        expected_capabilities_per_spec=4,
        expected_action_steps_per_spec=12,
        expected_route_patterns_per_spec=6,
        fallback_python_script_count_per_horizon=10,
        shard_count=32,
    )

    assert result["profile"] == "airbyte-stagehand-firecrawl-inspired-generated-spec-compilation-readiness-plan-v1"
    assert result["source"] == "generated_script_runs.spec_compilation_readiness_plan"
    assert result["compilation_model"] == (
        "ai_emits_declarative_spec_quartet_site_profile_route_spec_extraction_spec_action_plan_compiled_by_controlled_runtime_with_python_fallback_for_unsupported_edges"
    )
    assert "airbyte_declarative_source_yaml_manifest" in result["external_references"]
    assert "stagehand_browser_action_ir" in result["external_references"]
    assert "firecrawl_extract_schema_only_api" in result["external_references"]
    assert result["expected_script_count"] == 100
    assert result["expected_active_spec_versions_per_script"] == 2
    assert result["total_active_specs"] == 200

    quartet = result["spec_quartet"]
    sp = quartet["site_profile"]
    assert sp["row_count"] == 100
    assert sp["row_bytes"] == 512
    assert sp["total_bytes"] == 51_200
    assert "site_kind_bucket" in sp["row_shape"]
    assert "pagination_kind_bucket" in sp["row_shape"]

    rs = quartet["route_spec"]
    assert rs["row_count"] == 200 * 6
    assert rs["row_bytes"] == 192
    assert rs["total_bytes"] == 200 * 6 * 192
    assert "route_pattern_digest_prefix" in rs["row_shape"]
    assert rs["raw_url_pattern_persisted"] is False

    es = quartet["extraction_spec"]
    assert es["row_count"] == 200
    assert es["row_bytes"] == 384
    assert es["total_bytes"] == 200 * 384
    assert "quality_expectation_set_digest" in es["row_shape"]
    assert es["raw_field_definitions_persisted"] is False

    ap = quartet["action_plan"]
    assert ap["row_count"] == 200 * 12
    assert ap["row_bytes"] == 192
    assert ap["total_bytes"] == 200 * 12 * 192
    assert "action_kind_bucket" in ap["row_shape"]
    assert "selector_digest_prefix" in ap["row_shape"]
    assert "capability_id" in ap["row_shape"]
    assert ap["raw_selector_persisted"] is False

    grants = result["capability_grants"]
    assert grants["row_count"] == 200 * 4
    assert grants["row_bytes"] == 96
    assert "requests_fetch" in grants["capability_kind_set"]
    assert "browser_navigate" in grants["capability_kind_set"]
    assert "browser_click" in grants["capability_kind_set"]
    assert "extract_structured" in grants["capability_kind_set"]
    assert "emit_capture" in grants["capability_kind_set"]
    assert "emit_discovered_url" in grants["capability_kind_set"]

    cache = result["compiled_adapter_cache"]
    assert cache["row_count"] == 200
    assert cache["bytes_per_version"] == 32_768
    assert cache["total_bytes"] == 200 * 32_768
    assert cache["cache_storage_strategy"] == (
        "object_keyed_by_spec_version_digest_referenced_from_provenance_audit_ledger"
    )

    fallback = result["python_fallback"]
    assert fallback["count_per_horizon"] == 10
    assert fallback["rate_of_total_scripts"] == 0.1
    assert fallback["promotion_gate"] == "manual_reviewer_approval_via_route_package_acceptance"

    contract = result["spec_compilation_contract"]
    assert contract["ai_default_output_is_spec_quartet_not_python_source"] is True
    assert contract["controlled_runtime_compiles_spec_quartet_into_executable_adapter"] is True
    assert contract["every_action_plan_step_requires_an_explicit_capability_grant"] is True
    assert contract["spec_quartet_versioned_alongside_extraction_schema_version"] is True
    assert contract["python_fallback_only_for_edges_unsupported_by_spec_quartet_and_requires_route_package_governance"] is True
    assert contract["reviewer_promotion_required_before_compiled_adapter_runs_in_production"] is True
    assert contract["no_runtime_eval_of_ai_generated_python_without_reviewer_approval"] is True

    complement = result["complement_with"]
    assert complement["extraction_schema_migration_plan"].startswith(
        "spec_quartet_version_drives_extraction_schema_version_migration"
    )
    assert complement["provenance_audit_ledger_plan"].startswith(
        "compiled_adapter_cache_object_referenced_from_provenance_run_row"
    )
    assert complement["user_topic_intent_ledger_plan"].startswith(
        "intent_generating_state_must_produce_a_spec_quartet_set_not_python_source"
    )

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "script_id_plus_spec_version_hash"

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_spec_compiler" in limitations
    assert "not_runtime_adapter_executor" in limitations
    assert "not_runtime_capability_grant_writer" in limitations
    assert "not_runtime_python_fallback_runner" in limitations
    assert "not_reviewer_workflow_executor" in limitations
    assert "raw_selector_not_returned" in limitations
    assert "raw_field_definitions_not_returned" in limitations
    assert "raw_url_pattern_not_returned" in limitations
    assert "raw_python_source_not_returned" in limitations
    assert "raw_compiled_adapter_bytes_not_returned" in limitations


def test_generated_spec_compilation_readiness_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_script_count": 0},
        {"expected_active_spec_versions_per_script": 0},
        {"average_site_profile_row_bytes": 0},
        {"average_route_spec_row_bytes": 0},
        {"average_extraction_spec_row_bytes": 0},
        {"average_action_plan_row_bytes": 0},
        {"average_capability_grant_row_bytes": 0},
        {"average_compiled_adapter_cache_bytes_per_version": 0},
        {"expected_capabilities_per_spec": 0},
        {"expected_action_steps_per_spec": 0},
        {"expected_route_patterns_per_spec": 0},
        {"fallback_python_script_count_per_horizon": -1},
        {"fallback_python_script_count_per_horizon": 100_000_000_000, "expected_script_count": 10_000},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.spec_compilation_readiness_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_crawler_recurring_schedule_capacity_plan_sizes_site_topic_runs() -> None:
    service = GeneratedScriptRunService()

    result = service.recurring_schedule_capacity_plan(
        expected_site_count=100_000,
        topics_per_site=5,
        average_interval_hours=24,
        average_urls_per_run=50,
        average_schedule_row_bytes=256,
        worker_count=2_000,
        shard_count=2048,
        concurrency_policy="Forbid",
        starting_deadline_seconds=3600,
        successful_history_limit=1,
        failed_history_limit=3,
        time_zone="Etc/UTC",
    )

    assert result == {
        "profile": "dagster-temporal-inspired-generated-recurring-schedule-capacity-plan-v1",
        "source": "generated_script_runs.recurring_schedule_capacity_plan",
        "schedule_model": "site_topic_recurring_generated_crawler_runs",
        "expected_site_count": 100_000,
        "topics_per_site": 5,
        "estimated_site_topic_schedule_count": 500_000,
        "average_interval_hours": 24,
        "average_urls_per_run": 50,
        "estimated_daily_run_count": 500_000,
        "estimated_daily_url_budget": 25_000_000,
        "average_schedule_row_bytes": 256,
        "estimated_daily_schedule_row_bytes": 128_000_000,
        "estimated_daily_schedule_row_gibibytes": 0.119,
        "cronjob_control_plane": {
            "profile": "kubernetes-cronjob-inspired-generated-schedule-control-plane-v1",
            "concurrency_policy": "Forbid",
            "overlap_policy": "skip_due_tick_when_previous_site_topic_run_is_active",
            "starting_deadline_seconds": 3600,
            "missed_run_policy": "bound_catchup_window_and_count_missed_due_ticks",
            "time_zone": "Etc/UTC",
            "successful_history_limit": 1,
            "failed_history_limit": 3,
            "retained_history_row_count": 2_000_000,
            "retained_history_bytes": 512_000_000,
            "retained_history_gibibytes": 0.477,
            "scheduled_timestamp_field": "due_at_bucket",
        },
        "worker_assignment": {
            "worker_count": 2_000,
            "estimated_daily_runs_per_worker": 250,
            "assignment_policy": "site_topic_hash_to_worker_pool",
            "worker_pressure": "within_target",
        },
        "sharding": {
            "shard_count": 2048,
            "partition_key": "site_hash_plus_topic_bucket_plus_due_day",
            "estimated_daily_rows_per_shard": 245,
            "estimated_daily_bytes_per_shard": 62_720,
            "estimated_daily_mibibytes_per_shard": 0.06,
        },
        "schedule_row_shape": {
            "keys": ["site_id", "topic_bucket", "schedule_version", "due_at_bucket"],
            "values": ["script_id", "generated_spec_version", "last_success_bucket", "next_due_at", "priority_bucket"],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_script_source_persisted": False,
        },
        "schedule_boundaries": {
            "trigger_policy": "due_at_bucket_plus_site_topic_hash",
            "dedupe_key": "site_id_plus_topic_bucket_plus_schedule_version_plus_due_at_bucket",
            "cursor_policy": "compact_last_success_and_next_due_watermark",
            "cronjob_reference": "kubernetes_cronjob_concurrency_deadline_history_timezone",
            "learning_feedback_sink": "generated_script_runs_and_learning_export_snapshots",
            "promotion_gate": "manual_review_required_before_schedule_activation",
        },
        "limitations": [
            "capacity_plan_only",
            "cronjob_control_plane_only",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_run_launcher",
            "not_automation_request_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def test_generated_crawler_recurring_schedule_capacity_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_site_count": 0},
        {"topics_per_site": 0},
        {"average_interval_hours": 0},
        {"average_urls_per_run": 0},
        {"average_schedule_row_bytes": 0},
        {"worker_count": 0},
        {"shard_count": 0},
        {"concurrency_policy": "Serial"},
        {"starting_deadline_seconds": 9},
        {"successful_history_limit": -1},
        {"failed_history_limit": -1},
        {"time_zone": "TZ=UTC"},
        {"time_zone": "Mars/Base"},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.recurring_schedule_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_crawler_monitoring_window_capacity_plan_sizes_due_runs_without_request_creation() -> None:
    service = GeneratedScriptRunService()

    result = service.monitoring_window_capacity_plan(
        expected_site_count=100_000,
        topics_per_site=5,
        monitoring_window_hours=6,
        average_interval_hours=24,
        average_urls_per_run=50,
        average_monitoring_row_bytes=192,
        worker_count=2_000,
        shard_count=2048,
    )

    assert result == {
        "profile": "dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1",
        "source": "generated_script_runs.monitoring_window_capacity_plan",
        "monitoring_model": "site_topic_due_window_generated_crawler_monitoring",
        "expected_site_count": 100_000,
        "topics_per_site": 5,
        "estimated_site_topic_schedule_count": 500_000,
        "monitoring_window_hours": 6,
        "average_interval_hours": 24,
        "average_urls_per_run": 50,
        "estimated_due_run_count": 125_000,
        "estimated_due_url_budget": 6_250_000,
        "average_monitoring_row_bytes": 192,
        "estimated_monitoring_window_bytes": 24_000_000,
        "estimated_monitoring_window_gibibytes": 0.022,
        "worker_assignment": {
            "worker_count": 2_000,
            "estimated_due_runs_per_worker": 63,
            "estimated_due_urls_per_worker": 3_125,
            "assignment_policy": "site_topic_hash_to_worker_pool",
            "worker_pressure": "within_target",
        },
        "sharding": {
            "shard_count": 2048,
            "partition_key": "site_hash_plus_topic_bucket_plus_due_window",
            "estimated_due_rows_per_shard": 62,
            "estimated_due_bytes_per_shard": 11_904,
            "estimated_due_mibibytes_per_shard": 0.011,
        },
        "monitoring_row_shape": {
            "keys": ["site_id", "topic_bucket", "due_window_start", "schedule_version"],
            "values": [
                "script_id",
                "generated_spec_version",
                "last_success_bucket",
                "next_due_at_bucket",
                "quality_gate_status",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_script_source_persisted": False,
        },
        "monitoring_boundaries": {
            "due_window_policy": "bounded_due_window_scan_by_site_topic_hash",
            "request_creation_policy": "operator_or_scheduler_must_create_requests_separately",
            "dedupe_key": "site_id_plus_topic_bucket_plus_schedule_version_plus_due_window_start",
            "quality_gate": "latest_generated_script_run_quality_before_schedule_activation",
            "learning_feedback_sink": "generated_script_runs_and_learning_export_snapshots",
        },
        "limitations": [
            "capacity_plan_only",
            "not_schedule_daemon",
            "not_due_window_scan_runtime",
            "not_automation_request_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def test_generated_crawler_monitoring_window_capacity_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_site_count": 0},
        {"topics_per_site": 0},
        {"monitoring_window_hours": 0},
        {"average_interval_hours": 0},
        {"average_urls_per_run": 0},
        {"average_monitoring_row_bytes": 0},
        {"worker_count": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.monitoring_window_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_crawler_monitoring_change_evidence_plan_sizes_compact_drift_rows() -> None:
    service = GeneratedScriptRunService()

    result = service.monitoring_change_evidence_plan(
        expected_site_count=100_000,
        topics_per_site=5,
        retained_monitoring_window_count=30,
        average_runs_per_monitoring_window=1,
        drift_candidate_rate=0.12,
        average_change_evidence_row_bytes=224,
        shard_count=2048,
    )

    assert result == {
        "profile": "evidently-whylogs-inspired-generated-monitoring-change-evidence-plan-v1",
        "source": "generated_script_runs.monitoring_change_evidence_plan",
        "evidence_model": "compact_site_topic_monitoring_change_and_drift_evidence",
        "expected_site_count": 100_000,
        "topics_per_site": 5,
        "estimated_site_topic_monitor_count": 500_000,
        "retained_monitoring_window_count": 30,
        "average_runs_per_monitoring_window": 1,
        "estimated_change_evidence_row_count": 15_000_000,
        "drift_candidate_rate": 0.12,
        "estimated_drift_review_candidate_count": 1_800_000,
        "average_change_evidence_row_bytes": 224,
        "estimated_change_evidence_bytes": 3_360_000_000,
        "estimated_change_evidence_gibibytes": 3.129,
        "sharding": {
            "shard_count": 2048,
            "partition_key": "site_hash_plus_topic_bucket_plus_monitoring_window",
            "estimated_rows_per_shard": 7325,
            "estimated_bytes_per_shard": 1_640_800,
            "estimated_mibibytes_per_shard": 1.565,
        },
        "change_evidence_row_shape": {
            "keys": ["site_id", "topic_bucket", "monitoring_window", "script_id", "generated_spec_version"],
            "values": [
                "content_change_bucket",
                "saved_information_delta_bucket",
                "schema_validation_delta_bucket",
                "selector_drift_bucket",
                "near_duplicate_rate_bucket",
                "quality_gate_status",
                "recommended_review_action",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "raw_field_value_persisted": False,
            "raw_script_source_persisted": False,
        },
        "monitoring_change_boundaries": {
            "evidence_source": "latest_generated_script_runs_compact_summaries",
            "drift_policy": "windowed_aggregate_change_without_raw_page_text",
            "review_sink": "generated_learning_backlog_and_manual_review",
            "schedule_dependency": "recurring_schedule_capacity_plan_due_windows",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_drift_detector",
            "not_schedule_daemon",
            "not_due_window_scan_runtime",
            "not_automation_request_creation",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_training_job",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def test_generated_crawler_monitoring_change_evidence_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_site_count": 0},
        {"topics_per_site": 0},
        {"retained_monitoring_window_count": 0},
        {"average_runs_per_monitoring_window": 0},
        {"drift_candidate_rate": 0},
        {"drift_candidate_rate": 1.1},
        {"average_change_evidence_row_bytes": 0},
        {"shard_count": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.monitoring_change_evidence_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_generated_crawler_learning_snapshot_manifest_plan_shapes_checkpoint_metadata() -> None:
    service = GeneratedScriptRunService()

    result = service.learning_snapshot_manifest_plan(
        expected_export_row_count=48_000_000,
        average_manifest_entry_bytes=256,
        export_window_count=6,
        shard_count=2048,
        checkpoint_interval_windows=2,
    )

    assert result == {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-manifest-plan-v1",
        "source": "generated_script_runs.compact_learning_snapshot_manifest_plan",
        "manifest_model": "versioned_compact_learning_snapshot_manifest",
        "expected_export_row_count": 48_000_000,
        "average_manifest_entry_bytes": 256,
        "export_window_count": 6,
        "shard_count": 2048,
        "checkpoint_interval_windows": 2,
        "estimated_manifest_entry_count": 12_288,
        "estimated_manifest_bytes": 3_145_728,
        "estimated_manifest_mibibytes": 3.0,
        "estimated_checkpoint_count": 3,
        "estimated_rows_per_export_window": 8_000_000,
        "estimated_rows_per_shard_per_window": 3_907,
        "manifest_entry_shape": {
            "keys": ["snapshot_id", "export_window", "shard_id", "evidence_schema_version"],
            "lineage_fields": [
                "source_table",
                "source_run_watermark",
                "snapshot_created_at",
                "producer_version",
                "input_profile_digest",
            ],
            "statistics": [
                "row_count",
                "training_row_count",
                "validation_row_count",
                "byte_count",
                "learning_priority_counts",
                "learning_signal_counts",
            ],
            "integrity_fields": ["content_digest", "manifest_entry_digest"],
            "raw_url_persisted": False,
            "raw_text_persisted": False,
            "raw_script_source_persisted": False,
            "raw_prompt_persisted": False,
            "raw_completion_persisted": False,
        },
        "snapshot_boundaries": {
            "snapshot_format": "manifest_plus_compact_jsonl_or_parquet_parts",
            "versioning_policy": "monotonic_snapshot_id_with_export_window_watermark",
            "lineage_policy": "openlineage_style_dataset_facets_without_payloads",
            "change_policy": "delta_cdf_style_append_snapshot_manifest_only",
            "activation_gate": "manual_review_required",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_export_job",
            "not_snapshot_writer",
            "not_delta_table",
            "not_lineage_server",
            "not_training_job",
            "not_model_registry",
            "not_repair_job_creation",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }


def test_generated_crawler_learning_snapshot_manifest_plan_rejects_invalid_inputs() -> None:
    service = GeneratedScriptRunService()

    invalid_kwargs = [
        {"expected_export_row_count": 0},
        {"average_manifest_entry_bytes": 0},
        {"export_window_count": 0},
        {"shard_count": 0},
        {"checkpoint_interval_windows": 0},
    ]

    for kwargs in invalid_kwargs:
        try:
            service.learning_snapshot_manifest_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")


def test_promotion_readiness_profile_groups_recent_runs_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=301,
            script_id=21,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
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
                        "url": "https://good.example/article/1",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Useful", "url": "https://good.example/article/1"}],
                            "record_identity": {"key_fields": ["url"], "record_type": "article"},
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.1,
                                "useful_text_signature": {"digest": "digest-good"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff00"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "expected": 0.25, "actual": 0.1, "passed": True}
                            ],
                            "schema_field_expectations": [{"field": "title", "passed": True}],
                        },
                    },
                    {
                        "url": "https://good.example/article/2",
                        "success": True,
                        "result": {
                            "saved_records": [{"title": "Useful updated", "url": "https://good.example/article/2"}],
                            "record_identity": {"key_fields": ["url"], "record_type": "article"},
                            "readability_signal": {
                                "is_probably_readable": True,
                                "template_noise_ratio": 0.12,
                                "useful_text_signature": {"digest": "digest-good-updated"},
                                "near_duplicate_signature": {"fingerprint_hex": "ff01"},
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "expected": 0.25, "actual": 0.12, "passed": True}
                            ],
                            "schema_field_expectations": [{"field": "title", "passed": True}],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=302,
            script_id=22,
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
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": "https://bad.example/article/2",
                        "success": True,
                        "raw_validation_payload": "must-not-copy",
                        "result": {
                            "fields": {"title": "Template"},
                            "readability_signal": {
                                "is_probably_readable": False,
                                "template_noise_ratio": 0.8,
                            },
                        },
                        "benchmark_expectation": {
                            "quality_expectations": [
                                {"metric": "max_template_noise_ratio", "expected": 0.25, "actual": 0.8, "passed": False}
                            ],
                            "schema_field_expectations": [{"field": "author", "passed": False, "actual": "must-not-copy"}],
                        },
                    }
                ],
            },
            created_at=None,
        ),
        SimpleNamespace(
            id=303,
            script_id=23,
            provider="claude",
            pipeline_stage="profile",
            status="profiled",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status=None,
            acceptance_reason=None,
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={},
            evaluation_json={},
            created_at=None,
        ),
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.promotion_readiness_profile(db, limit=25)

    assert result == {
        "profile": "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1",
        "source": "generated_script_runs.validation_outcome_summary_and_saved_information_summary",
        "input_run_limit": 25,
        "input_run_count": 3,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "script_count": 3,
        "promotion_status_counts": {
            "insufficient_evidence": 1,
            "needs_repair": 2,
        },
        "candidate_profile_limit": 10,
        "candidate_profile_count": 3,
        "candidate_profile_total_count": 3,
        "candidate_profile_truncated": False,
        "candidate_profiles": [
            {
                "script_id": 21,
                "latest_run_id": 301,
                "run_count": 1,
                "validation_profiled_run_count": 1,
                "saved_information_profiled_run_count": 1,
                "accepted_run_count": 1,
                "needs_review_run_count": 0,
                "needs_repair_run_count": 0,
                "failed_expectation_count": 0,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 1.0,
                "record_identity_profiled_run_count": 1,
                "near_duplicate_storage_skip_candidate_count": 1,
                "near_duplicate_storage_skip_cluster_count": 1,
                "promotion_status": "needs_repair",
                "blockers": ["near_duplicate_storage_skip_pressure_present"],
            },
            {
                "script_id": 22,
                "latest_run_id": 302,
                "run_count": 1,
                "validation_profiled_run_count": 1,
                "saved_information_profiled_run_count": 1,
                "accepted_run_count": 0,
                "needs_review_run_count": 1,
                "needs_repair_run_count": 1,
                "failed_expectation_count": 2,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 0.0,
                "record_identity_profiled_run_count": 1,
                "near_duplicate_storage_skip_candidate_count": 0,
                "near_duplicate_storage_skip_cluster_count": 0,
                "promotion_status": "needs_repair",
                "blockers": ["validation_failures_present"],
            },
            {
                "script_id": 23,
                "latest_run_id": 303,
                "run_count": 1,
                "validation_profiled_run_count": 0,
                "saved_information_profiled_run_count": 0,
                "accepted_run_count": 0,
                "needs_review_run_count": 0,
                "needs_repair_run_count": 0,
                "failed_expectation_count": 0,
                "saved_information_hit_rate": 0.0,
                "low_noise_readable_rate": 0.0,
                "record_identity_profiled_run_count": 0,
                "near_duplicate_storage_skip_candidate_count": 0,
                "near_duplicate_storage_skip_cluster_count": 0,
                "promotion_status": "insufficient_evidence",
                "blockers": ["validation_outcome_missing", "saved_information_missing"],
            },
        ],
        "thresholds": {
            "min_saved_information_hit_rate": 0.8,
            "min_low_noise_readable_rate": 0.5,
            "max_near_duplicate_storage_skip_candidate_count": 0,
            "requires_record_identity_evidence": True,
            "requires_accepted_run": True,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "not_raw_validation_store",
            "not_raw_text_store",
            "not_prompt_retry",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://good.example" not in dumped
    assert "https://bad.example" not in dumped
    assert "must-not-copy" not in dumped
    assert "Useful" not in dumped
    assert "Template" not in dumped


def test_promotion_readiness_profile_bounds_candidate_profiles() -> None:
    rows = [
        SimpleNamespace(
            id=400 + index,
            script_id=100 + index,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated",
            model="gpt-5.5",
            provider_id="codex_local",
            provider_name="codex-local",
            wire_api="responses",
            acceptance_status=None,
            acceptance_reason=None,
            samples_json=[],
            profile_json={"stage": "profile"},
            generation_json={"stage": "generate"},
            evaluation_json={
                "stage": "evaluate",
                "trial_results": [
                    {
                        "url": f"https://example.com/article/{index}",
                        "success": True,
                    }
                ],
            },
            created_at=None,
        )
        for index in range(12)
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.promotion_readiness_profile(db, limit=25)

    assert result["candidate_profile_limit"] == 10
    assert result["candidate_profile_count"] == 10
    assert result["candidate_profile_total_count"] == 12
    assert result["candidate_profile_truncated"] is True
    assert [profile["script_id"] for profile in result["candidate_profiles"]] == list(range(100, 110))


def test_generated_crawler_deployment_profile_combines_registry_and_promotion_readiness_without_raw_payloads() -> None:
    scripts = [
        SimpleNamespace(id=21, status=ScriptStatus.ACTIVE, is_active=True, script_path="scripts/generated/active.py"),
        SimpleNamespace(id=22, status=ScriptStatus.TRIAL, is_active=True, script_path="scripts/generated/review.py"),
        SimpleNamespace(id=23, status=ScriptStatus.TRIAL, is_active=True, script_path="scripts/generated/repair.py"),
        SimpleNamespace(id=24, status=ScriptStatus.DISABLED, is_active=False, script_path="scripts/generated/off.py"),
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
    db = _GeneratedDeploymentDb({CrawlerScript: scripts, GeneratedScriptRun: runs})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_deployment_profile(db, limit=10)

    assert db.queries == [CrawlerScript, GeneratedScriptRun]
    assert result == {
        "profile": "dagster-inspired-generated-crawler-deployment-profile-v1",
        "source": "crawler_scripts_and_generated_script_runs",
        "script_limit": 10,
        "script_count": 4,
        "script_truncated": False,
        "input_run_limit": 10,
        "input_run_count": 3,
        "input_run_truncated": False,
        "active_script_count": 1,
        "registry_status_counts": {"active": 1, "disabled": 1, "trial": 2},
        "promotion_status_counts": {"needs_repair": 1, "review_candidate": 2},
        "deployment_status_counts": {
            "active": 1,
            "disabled": 1,
            "needs_repair": 1,
            "ready_for_review": 1,
        },
        "script_profiles": [
            {
                "script_id": 21,
                "registry_status": "active",
                "is_active": True,
                "latest_run_id": 501,
                "promotion_status": "review_candidate",
                "deployment_status": "active",
                "accepted_run_count": 1,
                "failed_expectation_count": 0,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 1.0,
                "blockers": [],
            },
            {
                "script_id": 22,
                "registry_status": "trial",
                "is_active": True,
                "latest_run_id": 502,
                "promotion_status": "review_candidate",
                "deployment_status": "ready_for_review",
                "accepted_run_count": 1,
                "failed_expectation_count": 0,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 1.0,
                "blockers": [],
            },
            {
                "script_id": 23,
                "registry_status": "trial",
                "is_active": True,
                "latest_run_id": 503,
                "promotion_status": "needs_repair",
                "deployment_status": "needs_repair",
                "accepted_run_count": 0,
                "failed_expectation_count": 2,
                "saved_information_hit_rate": 1.0,
                "low_noise_readable_rate": 0.0,
                "blockers": ["validation_failures_present"],
            },
            {
                "script_id": 24,
                "registry_status": "disabled",
                "is_active": False,
                "latest_run_id": None,
                "promotion_status": None,
                "deployment_status": "disabled",
                "accepted_run_count": 0,
                "failed_expectation_count": 0,
                "saved_information_hit_rate": 0.0,
                "low_noise_readable_rate": 0.0,
                "blockers": ["no_recent_generated_run"],
            },
        ],
        "limitations": [
            "compact_deployment_profile_only",
            "recent_runs_only",
            "bounded_scripts_only",
            "not_dagster_asset_graph",
            "not_schedule_runtime",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "Must not leak" not in dumped
    assert "Template" not in dumped
    assert "must-not-copy" not in dumped
    assert "scripts/generated" not in dumped


def test_generated_crawler_automation_plan_derives_schedule_sensor_and_repair_candidates_without_raw_payloads() -> None:
    scripts = [
        SimpleNamespace(id=21, status=ScriptStatus.ACTIVE, is_active=True, script_path="scripts/generated/active.py"),
        SimpleNamespace(id=22, status=ScriptStatus.TRIAL, is_active=True, script_path="scripts/generated/review.py"),
        SimpleNamespace(id=23, status=ScriptStatus.TRIAL, is_active=True, script_path="scripts/generated/repair.py"),
        SimpleNamespace(id=24, status=ScriptStatus.DISABLED, is_active=False, script_path="scripts/generated/off.py"),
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
    db = _GeneratedDeploymentDb({CrawlerScript: scripts, GeneratedScriptRun: runs})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_plan(db, limit=10)

    assert db.queries == [CrawlerScript, GeneratedScriptRun]
    assert result == {
        "profile": "dagster-inspired-generated-crawler-automation-plan-v1",
        "source": "generated_crawler_deployment_profile",
        "deployment_profile": {
            "profile": "dagster-inspired-generated-crawler-deployment-profile-v1",
            "script_limit": 10,
            "script_count": 4,
            "script_truncated": False,
            "input_run_limit": 10,
            "input_run_count": 3,
            "input_run_truncated": False,
            "deployment_status_counts": {
                "active": 1,
                "disabled": 1,
                "needs_repair": 1,
                "ready_for_review": 1,
            },
        },
        "candidate_limit": 10,
        "candidate_count": 3,
        "candidate_total_count": 3,
        "candidate_truncated": False,
        "schedule_candidate_count": 1,
        "sensor_candidate_count": 1,
        "repair_candidate_count": 1,
        "skipped_script_count": 1,
        "automation_status_counts": {
            "repair_candidate": 1,
            "schedule_candidate": 1,
            "sensor_candidate": 1,
            "skipped": 1,
        },
        "run_key_policy": {
            "profile": "dagster-inspired-generated-crawler-run-key-policy-v1",
            "dedupe_scope": "automation_kind_script_id_latest_run_id_deployment_status",
            "advisory_only": True,
        },
        "cursor_plan": {
            "profile": "dagster-inspired-generated-crawler-cursor-plan-v1",
            "cursor_source": "deployment_profile.script_profiles.latest_run_id",
            "stored_cursor": None,
            "advisory_only": True,
        },
        "schedule_candidates": [
            {
                "script_id": 21,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "latest_run_id": 501,
                "run_key": "generated-crawler:schedule:script-21:run-501:status-active",
                "trigger": "active_script_periodic_run",
                "cursor": {"latest_run_id": 501},
            }
        ],
        "sensor_candidates": [
            {
                "script_id": 22,
                "automation_kind": "sensor",
                "automation_status": "sensor_candidate",
                "deployment_status": "ready_for_review",
                "latest_run_id": 502,
                "run_key": "generated-crawler:sensor:script-22:run-502:status-ready_for_review",
                "trigger": "deployment_ready_for_manual_review",
                "cursor": {"latest_run_id": 502},
            }
        ],
        "repair_candidates": [
            {
                "script_id": 23,
                "automation_kind": "repair",
                "automation_status": "repair_candidate",
                "deployment_status": "needs_repair",
                "latest_run_id": 503,
                "run_key": "generated-crawler:repair:script-23:run-503:status-needs_repair",
                "trigger": "validation_blockers_present",
                "blockers": ["validation_failures_present"],
                "cursor": {"latest_run_id": 503},
            }
        ],
        "limitations": [
            "compact_automation_plan_only",
            "derived_from_deployment_profile",
            "not_schedule_runtime",
            "not_sensor_daemon",
            "not_persistent_cursor_store",
            "not_run_launcher",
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


def test_generated_crawler_recurring_schedule_readiness_profile_checks_schedule_candidates_without_enqueueing() -> None:
    scripts = [
        SimpleNamespace(id=21, status=ScriptStatus.ACTIVE, is_active=True, script_path="scripts/generated/active.py"),
        SimpleNamespace(id=22, status=ScriptStatus.ACTIVE, is_active=True, script_path="scripts/generated/queued.py"),
        SimpleNamespace(id=23, status=ScriptStatus.TRIAL, is_active=True, script_path="scripts/generated/review.py"),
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
            acceptance_status="accepted",
            acceptance_reason="benchmark_expectations_passed",
            samples_json=[],
            profile_json={},
            generation_json={"stage": "generate"},
            evaluation_json={"stage": "evaluate", "trial_results": [good_trial]},
            created_at=None,
        ),
    ]
    existing = SimpleNamespace(
        id=701,
        run_key="generated-crawler:schedule:script-22:run-502:status-active",
        script_id=22,
        latest_run_id=502,
        automation_kind="schedule",
        automation_status="schedule_candidate",
        deployment_status="active",
        trigger="active_script_periodic_run",
        request_status="pending",
        request_json={"candidate": {"url": "https://private.example/queued"}},
    )
    db = _GeneratedAutomationRequestDb(
        {
            CrawlerScript: scripts,
            GeneratedScriptRun: runs,
            GeneratedCrawlerAutomationRequest: [existing],
        }
    )
    service = GeneratedScriptRunService()

    result = service.recurring_schedule_readiness_profile(db, limit=10)

    assert db.committed is False
    assert db.added == []
    assert db.queries == [
        CrawlerScript,
        GeneratedScriptRun,
        GeneratedCrawlerAutomationRequest,
        GeneratedCrawlerAutomationRequest,
    ]
    assert result == {
        "profile": "dagster-kubernetes-cronjob-inspired-generated-recurring-schedule-readiness-profile-v1",
        "source": "generated_crawler_automation_plan_and_request_ledger",
        "schedule_limit": 10,
        "schedule_candidate_count": 2,
        "schedule_candidate_total_count": 2,
        "schedule_candidate_truncated": False,
        "schedule_readiness": {
            "status": "ready",
            "ready_schedule_count": 1,
            "queued_schedule_count": 1,
            "blocked_schedule_count": 0,
        },
        "readiness_status_counts": {"already_queued": 1, "schedule_ready": 1},
        "request_status_counts": {"pending": 1},
        "automation_plan": {
            "profile": "dagster-inspired-generated-crawler-automation-plan-v1",
            "candidate_limit": 10,
            "candidate_count": 3,
            "candidate_total_count": 3,
            "candidate_truncated": False,
            "automation_status_counts": {"schedule_candidate": 2, "sensor_candidate": 1},
        },
        "activation_gate": {
            "profile": "dagster-kubernetes-cronjob-inspired-generated-schedule-activation-gate-v1",
            "requires_active_script": True,
            "requires_latest_generated_run": True,
            "requires_idempotent_run_key": True,
            "creates_automation_requests": False,
            "launches_crawlers": False,
        },
        "schedule_profiles": [
            {
                "script_id": 21,
                "latest_run_id": 501,
                "run_key": "generated-crawler:schedule:script-21:run-501:status-active",
                "deployment_status": "active",
                "automation_status": "schedule_candidate",
                "trigger": "active_script_periodic_run",
                "existing_request_status": None,
                "readiness_status": "schedule_ready",
                "blockers": [],
            },
            {
                "script_id": 22,
                "latest_run_id": 502,
                "run_key": "generated-crawler:schedule:script-22:run-502:status-active",
                "deployment_status": "active",
                "automation_status": "schedule_candidate",
                "trigger": "active_script_periodic_run",
                "existing_request_status": "pending",
                "readiness_status": "already_queued",
                "blockers": ["schedule_request_already_recorded"],
            },
        ],
        "limitations": [
            "read_only_schedule_readiness_profile",
            "derived_from_automation_plan",
            "bounded_schedule_profiles",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_automation_request_creation",
            "not_crawler_execution",
            "not_persistent_cursor_store",
            "not_auto_script_promotion",
            "not_raw_validation_store",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "raw_script_source_not_returned",
            "raw_prompts_not_returned",
            "raw_completions_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "Must not leak" not in dumped
    assert "scripts/generated" not in dumped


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


def test_generated_crawler_automation_request_queue_profile_summarizes_pending_pressure_by_kind() -> None:
    now = datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            id=714,
            run_key="generated-crawler:schedule:script-34:run-514:status-active",
            script_id=34,
            latest_run_id=514,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/schedule-old"}},
        ),
        SimpleNamespace(
            id=715,
            run_key="generated-crawler:repair:script-35:run-515:status-needs_repair",
            script_id=35,
            latest_run_id=515,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 2, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/repair"}},
        ),
        SimpleNamespace(
            id=716,
            run_key="generated-crawler:schedule:script-36:run-516:status-active",
            script_id=36,
            latest_run_id=516,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 5, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/schedule-new"}},
        ),
        SimpleNamespace(
            id=717,
            run_key="generated-crawler:sensor:script-37:run-517:status-ready_for_review",
            script_id=37,
            latest_run_id=517,
            automation_kind="sensor",
            automation_status="sensor_candidate",
            deployment_status="ready_for_review",
            trigger="deployment_ready_for_manual_review",
            request_status="claimed",
            requested_at=datetime(2026, 5, 21, 9, 0, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/claimed"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_queue_profile(db, limit=3, now=now)

    assert db.committed is False
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-queue-profile-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 3,
        "observed_at": "2026-05-21T12:10:00+00:00",
        "pending_request_count": 3,
        "pending_sample_truncated": False,
        "pending_kind_counts": {"repair": 1, "schedule": 2},
        "oldest_pending_at": "2026-05-21T10:00:00+00:00",
        "oldest_pending_age_seconds": 7800,
        "pending_age_buckets": {"lt_5m": 0, "5m_to_1h": 0, "1h_to_6h": 3, "gte_6h": 0},
        "kind_profiles": {
            "repair": {
                "pending_request_count": 1,
                "oldest_pending_at": "2026-05-21T10:02:00+00:00",
                "oldest_pending_age_seconds": 7680,
                "pending_age_buckets": {"lt_5m": 0, "5m_to_1h": 0, "1h_to_6h": 1, "gte_6h": 0},
                "next_request_id": 715,
            },
            "schedule": {
                "pending_request_count": 2,
                "oldest_pending_at": "2026-05-21T10:00:00+00:00",
                "oldest_pending_age_seconds": 7800,
                "pending_age_buckets": {"lt_5m": 0, "5m_to_1h": 0, "1h_to_6h": 2, "gte_6h": 0},
                "next_request_id": 714,
            },
        },
        "execution_policy": {"launch_crawler": False, "read_only": True},
        "limitations": [
            "read_only_queue_profile",
            "bounded_pending_sample",
            "not_full_ledger_scan",
            "not_request_claim",
            "not_worker_lease",
            "not_claim_token_creation",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "not_cursor_advancement",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped


def test_generated_crawler_automation_request_queue_profile_filters_by_automation_kind() -> None:
    now = datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            id=718,
            automation_kind="schedule",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc),
        ),
        SimpleNamespace(
            id=719,
            automation_kind="repair",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 3, tzinfo=timezone.utc),
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_queue_profile(
        db,
        limit=10,
        automation_kind=" repair ",
        now=now,
    )

    assert db.committed is False
    assert result["automation_kind_filter"] == "repair"
    assert result["pending_request_count"] == 1
    assert result["pending_kind_counts"] == {"repair": 1}
    assert result["kind_profiles"]["repair"]["next_request_id"] == 719
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "automation_kind_filter": "repair",
    }


def test_generated_crawler_automation_request_health_profile_summarizes_claim_pressure_without_raw_payloads() -> None:
    now = datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            id=721,
            run_key="generated-crawler:schedule:script-41:run-601:status-active",
            script_id=41,
            latest_run_id=601,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 1, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/pending"}},
            claimed_by_worker=None,
            claimed_at=None,
            claim_expires_at=None,
            claim_token_hash=None,
            claim_token_hash_prefix=None,
            claim_count=0,
            claim_json={},
            completed_at=None,
            completion_status=None,
            completion_json=None,
        ),
        SimpleNamespace(
            id=722,
            run_key="generated-crawler:sensor:script-42:run-602:status-ready_for_review",
            script_id=42,
            latest_run_id=602,
            automation_kind="sensor",
            automation_status="sensor_candidate",
            deployment_status="ready_for_review",
            trigger="deployment_ready_for_manual_review",
            request_status="claimed",
            requested_at=datetime(2026, 5, 21, 10, 2, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/renewable"}},
            claimed_by_worker="active-worker",
            claimed_at=datetime(2026, 5, 21, 12, 7, tzinfo=timezone.utc),
            claim_expires_at=datetime(2026, 5, 21, 12, 20, tzinfo=timezone.utc),
            claim_token_hash="a" * 64,
            claim_token_hash_prefix="a" * 16,
            claim_count=1,
            claim_json={
                "profile": "temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-metadata-v1",
                "worker_id": "active-worker",
                "worker_stage": "saving",
                "heartbeat_at": "2026-05-21T12:08:00+00:00",
                "raw_url": "https://private.example/renewable",
            },
            completed_at=None,
            completion_status=None,
            completion_json=None,
        ),
        SimpleNamespace(
            id=723,
            run_key="generated-crawler:repair:script-43:run-603:status-needs_repair",
            script_id=43,
            latest_run_id=603,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="claimed",
            requested_at=datetime(2026, 5, 21, 10, 3, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/stale"}},
            claimed_by_worker="lost-worker",
            claimed_at=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
            claim_expires_at=datetime(2026, 5, 21, 12, 5, tzinfo=timezone.utc),
            claim_token_hash="b" * 64,
            claim_token_hash_prefix="b" * 16,
            claim_count=3,
            claim_json={"worker_id": "lost-worker", "raw_url": "https://private.example/stale"},
            completed_at=None,
            completion_status=None,
            completion_json=None,
        ),
        SimpleNamespace(
            id=724,
            run_key="generated-crawler:schedule:script-44:run-604:status-active",
            script_id=44,
            latest_run_id=604,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 10, 4, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/dead"}},
            claimed_by_worker=None,
            claimed_at=None,
            claim_expires_at=None,
            claim_token_hash=None,
            claim_token_hash_prefix=None,
            claim_count=3,
            claim_json={},
            completed_at=datetime(2026, 5, 21, 12, 8, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
                "failure_reason": "max_stalled_count_exceeded",
            },
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_health_profile(
        db,
        limit=3,
        max_stalled_count=3,
        now=now,
    )

    assert db.committed is False
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 3,
        "max_stalled_count": 3,
        "sampled_request_count": 3,
        "request_sample_truncated": True,
        "observed_at": "2026-05-21T12:10:00+00:00",
        "request_status_counts": {"claimed": 2, "pending": 1},
        "automation_kind_counts": {"repair": 1, "schedule": 1, "sensor": 1},
        "claim_pressure": {
            "claimed_request_count": 2,
            "renewable_claim_count": 1,
            "stale_claim_count": 1,
            "max_stalled_risk_count": 1,
            "dead_lettered_request_count": 0,
        },
        "heartbeat_pressure": {
            "heartbeat_reported_claim_count": 1,
            "heartbeat_missing_claim_count": 1,
            "latest_heartbeat_at": "2026-05-21T12:08:00+00:00",
            "latest_heartbeat_age_seconds": 120,
            "worker_stage_counts": {"saving": 1},
        },
        "stale_requests": [
            {
                "request_id": 723,
                "run_key": "generated-crawler:repair:script-43:run-603:status-needs_repair",
                "script_id": 43,
                "latest_run_id": 603,
                "automation_kind": "repair",
                "automation_status": "repair_candidate",
                "deployment_status": "needs_repair",
                "trigger": "validation_blockers_present",
                "request_status": "claimed",
                "requested_at": "2026-05-21T10:03:00+00:00",
                "claimed_by_worker": "lost-worker",
                "claimed_at": "2026-05-21T12:00:00+00:00",
                "claim_expires_at": "2026-05-21T12:05:00+00:00",
                "claim_token_hash_prefix": "b" * 16,
                "claim_count": 3,
            }
        ],
        "dead_lettered_requests": [],
        "execution_policy": {"launch_crawler": False, "read_only": True},
        "limitations": [
            "read_only_health_profile",
            "bounded_recent_sample",
            "not_full_ledger_scan",
            "not_reclaim_operation",
            "not_request_claim",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "not_worker_liveness_probe",
            "not_background_reclaim_scheduler",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_script_source_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "a" * 64 not in dumped
    assert "b" * 64 not in dumped


def test_generated_crawler_automation_request_health_profile_filters_by_automation_kind() -> None:
    now = datetime(2026, 5, 21, 12, 10, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            id=725,
            run_key="generated-crawler:schedule:script-45:run-605:status-active",
            script_id=45,
            latest_run_id=605,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 10, 1, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/schedule"}},
            claimed_by_worker=None,
            claimed_at=None,
            claim_expires_at=None,
            claim_token_hash=None,
            claim_token_hash_prefix=None,
            claim_count=0,
            claim_json={},
            completed_at=None,
            completion_status=None,
            completion_json=None,
        ),
        SimpleNamespace(
            id=726,
            run_key="generated-crawler:repair:script-46:run-606:status-needs_repair",
            script_id=46,
            latest_run_id=606,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="claimed",
            requested_at=datetime(2026, 5, 21, 10, 2, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/repair"}},
            claimed_by_worker="repair-worker",
            claimed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            claim_expires_at=datetime(2026, 5, 21, 12, 4, tzinfo=timezone.utc),
            claim_token_hash="c" * 64,
            claim_token_hash_prefix="c" * 16,
            claim_count=2,
            claim_json={"worker_id": "repair-worker", "raw_url": "https://private.example/repair"},
            completed_at=None,
            completion_status=None,
            completion_json=None,
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_health_profile(
        db,
        limit=20,
        max_stalled_count=3,
        automation_kind="repair",
        now=now,
    )

    assert db.committed is False
    assert result["automation_kind_filter"] == "repair"
    assert result["sampled_request_count"] == 1
    assert result["request_status_counts"] == {"claimed": 1}
    assert result["automation_kind_counts"] == {"repair": 1}
    assert result["claim_pressure"]["stale_claim_count"] == 1
    assert result["stale_requests"][0]["request_id"] == 726
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "automation_kind_filter": "repair",
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "c" * 64 not in dumped


def test_generated_crawler_automation_request_dead_letter_review_summarizes_failed_requests_without_raw_payloads() -> None:
    rows = [
        SimpleNamespace(
            id=731,
            run_key="generated-crawler:schedule:script-51:run-701:status-active",
            script_id=51,
            latest_run_id=701,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 1, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/dead"}, "script_path": "scripts/generated/a.py"},
            claimed_by_worker=None,
            claimed_at=None,
            claim_expires_at=None,
            claim_token_hash="a" * 64,
            claim_token_hash_prefix="a" * 16,
            claim_count=3,
            claim_json={"previous_claim": {"claimed_by_worker": "lost-worker"}},
            completed_at=datetime(2026, 5, 21, 12, 8, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
                "failure_reason": "max_stalled_count_exceeded",
                "max_stalled_count": 3,
                "claim_count": 3,
                "previous_claim": {
                    "claimed_by_worker": "lost-worker",
                    "raw_url": "https://private.example/dead",
                },
            },
        ),
        SimpleNamespace(
            id=732,
            run_key="generated-crawler:repair:script-52:run-702:status-needs_repair",
            script_id=52,
            latest_run_id=702,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 2, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/failed"}},
            claimed_by_worker="worker-secret",
            claimed_at=datetime(2026, 5, 21, 11, 55, tzinfo=timezone.utc),
            claim_expires_at=datetime(2026, 5, 21, 12, 20, tzinfo=timezone.utc),
            claim_token_hash="b" * 64,
            claim_token_hash_prefix="b" * 16,
            claim_count=1,
            claim_json={"worker_id": "worker-secret"},
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "worker_id": "worker-secret",
                "summary": {
                    "reason": "worker_failed",
                    "error_type": "TimeoutError",
                    "raw_url": "https://private.example/failed",
                },
            },
        ),
        SimpleNamespace(
            id=733,
            run_key="generated-crawler:sensor:script-53:run-703:status-ready_for_review",
            script_id=53,
            latest_run_id=703,
            automation_kind="sensor",
            automation_status="sensor_candidate",
            deployment_status="ready_for_review",
            trigger="deployment_ready_for_manual_review",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 3, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/third"}},
            claimed_by_worker=None,
            claimed_at=None,
            claim_expires_at=None,
            claim_token_hash=None,
            claim_token_hash_prefix=None,
            claim_count=1,
            claim_json={},
            completed_at=datetime(2026, 5, 21, 12, 3, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"profile": "other-profile", "failure_reason": "third"},
        ),
        SimpleNamespace(
            id=734,
            run_key="generated-crawler:schedule:script-54:run-704:status-active",
            script_id=54,
            latest_run_id=704,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="pending",
            requested_at=datetime(2026, 5, 21, 9, 4, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/pending"}},
            claimed_by_worker=None,
            claimed_at=None,
            claim_expires_at=None,
            claim_token_hash=None,
            claim_token_hash_prefix=None,
            claim_count=0,
            claim_json={},
            completed_at=None,
            completion_status=None,
            completion_json=None,
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_dead_letter_review(db, limit=2)

    assert db.committed is False
    assert db.queries == [GeneratedCrawlerAutomationRequest]
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 2,
        "request_status_filter": "failed",
        "failed_request_count": 2,
        "review_truncated": True,
        "automation_kind_counts": {"repair": 1, "schedule": 1},
        "completion_profile_counts": {
            "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1": 1,
            "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1": 1,
        },
        "failure_reason_counts": {"max_stalled_count_exceeded": 1, "worker_failed": 1},
        "dead_lettered_request_count": 1,
        "review_cards": [
            {
                "request_id": 731,
                "run_key": "generated-crawler:schedule:script-51:run-701:status-active",
                "script_id": 51,
                "latest_run_id": 701,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "failed",
                "requested_at": "2026-05-21T09:01:00+00:00",
                "completed_at": "2026-05-21T12:08:00+00:00",
                "completion_status": "failed",
                "claim_count": 3,
                "completion_profile": (
                    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1"
                ),
                "failure_reason": "max_stalled_count_exceeded",
                "max_stalled_count": 3,
                "review_action": "manual_review_before_requeue",
            },
            {
                "request_id": 732,
                "run_key": "generated-crawler:repair:script-52:run-702:status-needs_repair",
                "script_id": 52,
                "latest_run_id": 702,
                "automation_kind": "repair",
                "automation_status": "repair_candidate",
                "deployment_status": "needs_repair",
                "trigger": "validation_blockers_present",
                "request_status": "failed",
                "requested_at": "2026-05-21T09:02:00+00:00",
                "completed_at": "2026-05-21T12:02:00+00:00",
                "completion_status": "failed",
                "claim_count": 1,
                "completion_profile": (
                    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1"
                ),
                "failure_reason": "worker_failed",
                "error_type": "TimeoutError",
                "review_action": "inspect_worker_failure_summary",
            },
        ],
        "execution_policy": {"launch_crawler": False, "read_only": True, "retry_request": False},
        "limitations": [
            "read_only_dead_letter_review",
            "bounded_recent_sample",
            "not_full_ledger_scan",
            "not_reclaim_operation",
            "not_retry_operation",
            "not_request_claim",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "scripts/generated" not in dumped
    assert "worker-secret" not in dumped
    assert "lost-worker" not in dumped
    assert "a" * 16 not in dumped
    assert "b" * 16 not in dumped
    assert "a" * 64 not in dumped
    assert "b" * 64 not in dumped


def test_generated_crawler_automation_request_dead_letter_review_filters_by_automation_kind() -> None:
    rows = [
        SimpleNamespace(
            id=737,
            run_key="generated-crawler:schedule:script-57:run-707:status-active",
            script_id=57,
            latest_run_id=707,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 1, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/schedule"}},
            claimed_by_worker=None,
            claimed_at=None,
            claim_expires_at=None,
            claim_token_hash="a" * 64,
            claim_token_hash_prefix="a" * 16,
            claim_count=3,
            claim_json={},
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
                "failure_reason": "max_stalled_count_exceeded",
                "max_stalled_count": 3,
            },
        ),
        SimpleNamespace(
            id=738,
            run_key="generated-crawler:repair:script-58:run-708:status-needs_repair",
            script_id=58,
            latest_run_id=708,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 2, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/repair"}},
            claimed_by_worker="raw-worker",
            claimed_at=datetime(2026, 5, 21, 11, 55, tzinfo=timezone.utc),
            claim_expires_at=datetime(2026, 5, 21, 12, 20, tzinfo=timezone.utc),
            claim_token_hash="b" * 64,
            claim_token_hash_prefix="b" * 16,
            claim_count=1,
            claim_json={"worker_id": "raw-worker"},
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "summary": {
                    "reason": "worker_failed",
                    "error_type": "TimeoutError",
                    "raw_url": "https://private.example/repair",
                },
            },
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_dead_letter_review(
        db,
        limit=20,
        automation_kind="repair",
    )

    assert db.committed is False
    assert result["automation_kind_filter"] == "repair"
    assert result["failed_request_count"] == 1
    assert result["automation_kind_counts"] == {"repair": 1}
    assert result["failure_reason_counts"] == {"worker_failed": 1}
    assert result["review_cards"][0]["request_id"] == 738
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "retry_request": False,
        "automation_kind_filter": "repair",
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "raw-worker" not in dumped
    assert "b" * 64 not in dumped


def test_generated_crawler_automation_request_completion_outcome_profile_summarizes_terminal_outcomes() -> None:
    rows = [
        SimpleNamespace(
            id=741,
            automation_kind="schedule",
            request_status="completed",
            completion_status="completed",
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            requested_at=datetime(2026, 5, 21, 10, 1, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/completed"}},
            claim_token_hash="a" * 64,
            claim_token_hash_prefix="a" * 16,
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "worker_id": "worker-secret",
                "summary": {"saved_record_count": 2, "raw_url": "https://private.example/completed"},
            },
        ),
        SimpleNamespace(
            id=742,
            automation_kind="repair",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            requested_at=datetime(2026, 5, 21, 10, 2, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/failed"}},
            claim_token_hash="b" * 64,
            claim_token_hash_prefix="b" * 16,
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "summary": {"reason": "worker_failed", "error_type": "TimeoutError"},
            },
        ),
        SimpleNamespace(
            id=743,
            automation_kind="schedule",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 3, tzinfo=timezone.utc),
            requested_at=datetime(2026, 5, 21, 10, 3, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/dead"}},
            claim_token_hash="c" * 64,
            claim_token_hash_prefix="c" * 16,
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
                "failure_reason": "max_stalled_count_exceeded",
            },
        ),
        SimpleNamespace(
            id=744,
            automation_kind="sensor",
            request_status="pending",
            completion_status=None,
            completed_at=None,
            requested_at=datetime(2026, 5, 21, 10, 4, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/pending"}},
            completion_json=None,
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_completion_outcome_profile(db, limit=3)

    assert db.committed is False
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-outcome-profile-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 3,
        "terminal_request_count": 3,
        "terminal_sample_truncated": False,
        "completion_status_counts": {"completed": 1, "failed": 2},
        "automation_kind_counts": {"repair": 1, "schedule": 2},
        "failure_reason_counts": {"max_stalled_count_exceeded": 1, "worker_failed": 1},
        "dead_lettered_request_count": 1,
        "kind_outcome_profiles": {
            "repair": {
                "terminal_request_count": 1,
                "completion_status_counts": {"failed": 1},
                "failure_reason_counts": {"worker_failed": 1},
                "dead_lettered_request_count": 0,
            },
            "schedule": {
                "terminal_request_count": 2,
                "completion_status_counts": {"completed": 1, "failed": 1},
                "failure_reason_counts": {"max_stalled_count_exceeded": 1},
                "dead_lettered_request_count": 1,
            },
        },
        "execution_policy": {"launch_crawler": False, "read_only": True, "retry_request": False},
        "limitations": [
            "read_only_completion_outcome_profile",
            "bounded_terminal_sample",
            "not_full_ledger_scan",
            "not_retry_operation",
            "not_request_claim",
            "not_worker_lease",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_auto_script_promotion",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "worker-secret" not in dumped
    assert "a" * 64 not in dumped
    assert "b" * 64 not in dumped
    assert "c" * 64 not in dumped


def test_generated_crawler_automation_request_completion_outcome_profile_filters_by_automation_kind() -> None:
    rows = [
        SimpleNamespace(
            id=745,
            automation_kind="schedule",
            request_status="completed",
            completion_status="completed",
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            completion_json={"profile": "completion"},
        ),
        SimpleNamespace(
            id=746,
            automation_kind="repair",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            completion_json={"profile": "completion", "failure_reason": "repair_failed"},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_completion_outcome_profile(
        db,
        limit=10,
        automation_kind=" repair ",
    )

    assert db.committed is False
    assert result["automation_kind_filter"] == "repair"
    assert result["terminal_request_count"] == 1
    assert result["completion_status_counts"] == {"failed": 1}
    assert result["automation_kind_counts"] == {"repair": 1}
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "retry_request": False,
        "automation_kind_filter": "repair",
    }


def test_generated_crawler_automation_request_improvement_priority_profile_summarizes_failed_actions() -> None:
    rows = [
        SimpleNamespace(
            id=751,
            automation_kind="schedule",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/dead"}},
            claim_token_hash="a" * 64,
            claim_token_hash_prefix="a" * 16,
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
                "failure_reason": "max_stalled_count_exceeded",
                "previous_claim": {"claimed_by_worker": "raw-worker", "raw_url": "https://private.example/dead"},
            },
        ),
        SimpleNamespace(
            id=752,
            automation_kind="repair",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/timeout"}},
            claim_token_hash="b" * 64,
            claim_token_hash_prefix="b" * 16,
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "summary": {"reason": "worker_failed", "error_type": "TimeoutError"},
            },
        ),
        SimpleNamespace(
            id=753,
            automation_kind="repair",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 3, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/schema"}},
            claim_token_hash="c" * 64,
            claim_token_hash_prefix="c" * 16,
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"},
            },
        ),
        SimpleNamespace(
            id=754,
            automation_kind="schedule",
            request_status="completed",
            completion_status="completed",
            completed_at=datetime(2026, 5, 21, 12, 4, tzinfo=timezone.utc),
            request_json={"candidate": {"url": "https://private.example/completed"}},
            completion_json={"summary": {"saved_record_count": 1}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_improvement_priority_profile(db, limit=3)

    assert db.committed is False
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-improvement-priority-profile-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 3,
        "failed_request_count": 3,
        "failed_sample_truncated": False,
        "automation_kind_counts": {"repair": 2, "schedule": 1},
        "failure_reason_counts": {
            "max_stalled_count_exceeded": 1,
            "schema_validation_failed": 1,
            "worker_failed": 1,
        },
        "repair_action_counts": {
            "inspect_worker_runtime": 1,
            "manual_review_before_requeue": 1,
            "prioritize_generated_spec_or_schema_repair": 1,
        },
        "improvement_priority_profiles": [
            {
                "repair_action": "manual_review_before_requeue",
                "priority_rank": 1,
                "failed_request_count": 1,
                "automation_kind_counts": {"schedule": 1},
                "failure_reason_counts": {"max_stalled_count_exceeded": 1},
                "dead_lettered_request_count": 1,
                "sample_request_ids": [751],
            },
            {
                "repair_action": "prioritize_generated_spec_or_schema_repair",
                "priority_rank": 2,
                "failed_request_count": 1,
                "automation_kind_counts": {"repair": 1},
                "failure_reason_counts": {"schema_validation_failed": 1},
                "dead_lettered_request_count": 0,
                "sample_request_ids": [753],
            },
            {
                "repair_action": "inspect_worker_runtime",
                "priority_rank": 3,
                "failed_request_count": 1,
                "automation_kind_counts": {"repair": 1},
                "failure_reason_counts": {"worker_failed": 1},
                "dead_lettered_request_count": 0,
                "sample_request_ids": [752],
            },
        ],
        "execution_policy": {"launch_crawler": False, "read_only": True, "retry_request": False},
        "limitations": [
            "read_only_improvement_priority_profile",
            "bounded_failed_sample",
            "not_full_ledger_scan",
            "not_retry_operation",
            "not_requeue_operation",
            "not_request_claim",
            "not_worker_lease",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_auto_script_promotion",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "raw-worker" not in dumped
    assert "a" * 64 not in dumped
    assert "b" * 64 not in dumped
    assert "c" * 64 not in dumped


def test_generated_crawler_automation_request_improvement_priority_profile_filters_by_automation_kind() -> None:
    rows = [
        SimpleNamespace(
            id=755,
            automation_kind="schedule",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            completion_json={"failure_reason": "max_stalled_count_exceeded"},
        ),
        SimpleNamespace(
            id=756,
            automation_kind="repair",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            completion_json={"summary": {"reason": "schema_validation_failed"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_improvement_priority_profile(
        db,
        limit=10,
        automation_kind=" repair ",
    )

    assert db.committed is False
    assert result["automation_kind_filter"] == "repair"
    assert result["failed_request_count"] == 1
    assert result["automation_kind_counts"] == {"repair": 1}
    assert result["repair_action_counts"] == {"prioritize_generated_spec_or_schema_repair": 1}
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "retry_request": False,
        "automation_kind_filter": "repair",
    }


def test_generated_crawler_automation_request_repair_advisory_preview_returns_bounded_action_items() -> None:
    rows = [
        SimpleNamespace(
            id=761,
            run_key="generated-crawler:schedule:script-61:run-761:status-active",
            script_id=61,
            latest_run_id=761,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 1, tzinfo=timezone.utc),
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            claim_count=3,
            request_json={"candidate": {"url": "https://private.example/dead"}, "script_source": "secret"},
            claim_json={"claimed_by_worker": "raw-worker", "raw_url": "https://private.example/dead"},
            claim_token_hash="a" * 64,
            claim_token_hash_prefix="a" * 16,
            completion_status="failed",
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1",
                "failure_reason": "max_stalled_count_exceeded",
                "max_stalled_count": 3,
            },
        ),
        SimpleNamespace(
            id=762,
            run_key="generated-crawler:repair:script-62:run-762:status-needs_repair",
            script_id=62,
            latest_run_id=762,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 2, tzinfo=timezone.utc),
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            claim_count=1,
            request_json={"candidate": {"url": "https://private.example/schema"}},
            claim_json={"claimed_by_worker": "raw-worker"},
            claim_token_hash="b" * 64,
            claim_token_hash_prefix="b" * 16,
            completion_status="failed",
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"},
            },
        ),
        SimpleNamespace(
            id=763,
            run_key="generated-crawler:repair:script-63:run-763:status-needs_repair",
            script_id=63,
            latest_run_id=763,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="failed",
            requested_at=datetime(2026, 5, 21, 9, 3, tzinfo=timezone.utc),
            completed_at=datetime(2026, 5, 21, 12, 3, tzinfo=timezone.utc),
            claim_count=1,
            request_json={"candidate": {"url": "https://private.example/timeout"}},
            completion_status="failed",
            completion_json={"summary": {"reason": "worker_failed", "error_type": "TimeoutError"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_repair_advisory_preview(db, limit=2)

    assert db.committed is False
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-repair-advisory-preview-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 2,
        "failed_request_count": 2,
        "failed_sample_truncated": True,
        "repair_action_counts": {
            "manual_review_before_requeue": 1,
            "prioritize_generated_spec_or_schema_repair": 1,
        },
        "advisory_repair_items": [
            {
                "request_id": 761,
                "run_key": "generated-crawler:schedule:script-61:run-761:status-active",
                "script_id": 61,
                "latest_run_id": 761,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "failed",
                "requested_at": "2026-05-21T09:01:00+00:00",
                "completed_at": "2026-05-21T12:01:00+00:00",
                "completion_status": "failed",
                "claim_count": 3,
                "completion_profile": (
                    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1"
                ),
                "failure_reason": "max_stalled_count_exceeded",
                "repair_action": "manual_review_before_requeue",
                "advisory_priority_rank": 1,
                "dead_lettered": True,
            },
            {
                "request_id": 762,
                "run_key": "generated-crawler:repair:script-62:run-762:status-needs_repair",
                "script_id": 62,
                "latest_run_id": 762,
                "automation_kind": "repair",
                "automation_status": "repair_candidate",
                "deployment_status": "needs_repair",
                "trigger": "validation_blockers_present",
                "request_status": "failed",
                "requested_at": "2026-05-21T09:02:00+00:00",
                "completed_at": "2026-05-21T12:02:00+00:00",
                "completion_status": "failed",
                "claim_count": 1,
                "completion_profile": (
                    "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1"
                ),
                "failure_reason": "schema_validation_failed",
                "error_type": "ValidationError",
                "repair_action": "prioritize_generated_spec_or_schema_repair",
                "advisory_priority_rank": 2,
                "dead_lettered": False,
            },
        ],
        "execution_policy": {"launch_crawler": False, "read_only": True, "retry_request": False},
        "limitations": [
            "read_only_repair_advisory_preview",
            "bounded_failed_sample",
            "not_full_ledger_scan",
            "not_retry_operation",
            "not_requeue_operation",
            "not_request_claim",
            "not_worker_lease",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_auto_script_promotion",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "raw-worker" not in dumped
    assert "secret" not in dumped
    assert "a" * 64 not in dumped
    assert "b" * 64 not in dumped


def test_generated_crawler_automation_request_repair_advisory_preview_filters_by_automation_kind() -> None:
    rows = [
        SimpleNamespace(
            id=765,
            automation_kind="schedule",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"failure_reason": "max_stalled_count_exceeded"},
        ),
        SimpleNamespace(
            id=766,
            automation_kind="repair",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"summary": {"reason": "schema_validation_failed"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_repair_advisory_preview(
        db,
        limit=20,
        automation_kind=" repair ",
    )

    assert db.committed is False
    assert result["automation_kind_filter"] == "repair"
    assert result["failed_request_count"] == 1
    assert result["repair_action_counts"] == {"prioritize_generated_spec_or_schema_repair": 1}
    assert result["advisory_repair_items"][0]["request_id"] == 766
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "retry_request": False,
        "automation_kind_filter": "repair",
    }


def test_generated_crawler_automation_request_repair_advisory_preview_filters_by_repair_action() -> None:
    rows = [
        SimpleNamespace(
            id=767,
            automation_kind="schedule",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"failure_reason": "max_stalled_count_exceeded"},
        ),
        SimpleNamespace(
            id=768,
            automation_kind="repair",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"}},
        ),
        SimpleNamespace(
            id=769,
            automation_kind="repair",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 3, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"summary": {"reason": "worker_failed", "error_type": "TimeoutError"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_repair_advisory_preview(
        db,
        limit=20,
        repair_action=" prioritize_generated_spec_or_schema_repair ",
    )

    assert db.committed is False
    assert result["repair_action_filter"] == "prioritize_generated_spec_or_schema_repair"
    assert result["failed_request_count"] == 1
    assert result["repair_action_counts"] == {"prioritize_generated_spec_or_schema_repair": 1}
    assert result["advisory_repair_items"][0]["request_id"] == 768
    assert result["advisory_repair_items"][0]["repair_action"] == "prioritize_generated_spec_or_schema_repair"
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "retry_request": False,
        "repair_action_filter": "prioritize_generated_spec_or_schema_repair",
    }


def test_generated_crawler_automation_request_repair_advisory_preview_filters_by_failure_reason() -> None:
    rows = [
        SimpleNamespace(
            id=770,
            automation_kind="schedule",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 1, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"failure_reason": "max_stalled_count_exceeded"},
        ),
        SimpleNamespace(
            id=771,
            automation_kind="repair",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 2, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"}},
        ),
        SimpleNamespace(
            id=772,
            automation_kind="repair",
            request_status="failed",
            completed_at=datetime(2026, 5, 21, 12, 3, tzinfo=timezone.utc),
            completion_status="failed",
            completion_json={"summary": {"reason": "worker_failed", "error_type": "TimeoutError"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_repair_advisory_preview(
        db,
        limit=20,
        failure_reason=" schema_validation_failed ",
    )

    assert db.committed is False
    assert result["failure_reason_filter"] == "schema_validation_failed"
    assert result["failed_request_count"] == 1
    assert result["repair_action_counts"] == {"prioritize_generated_spec_or_schema_repair": 1}
    assert result["advisory_repair_items"][0]["request_id"] == 771
    assert result["advisory_repair_items"][0]["failure_reason"] == "schema_validation_failed"
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "retry_request": False,
        "failure_reason_filter": "schema_validation_failed",
    }


def test_generated_crawler_automation_request_retry_backoff_profile_classifies_failed_requests_without_payloads() -> None:
    now = datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc)
    rows = [
        SimpleNamespace(
            id=773,
            run_key="generated-crawler:schedule:script-73:run-773:status-active",
            script_id=73,
            latest_run_id=773,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="failed",
            completion_status="failed",
            completed_at=now - timedelta(minutes=30),
            claim_count=1,
            request_json={"candidate": {"url": "https://private.example/ready"}, "script_source": "secret"},
            claim_json={"claimed_by_worker": "raw-worker"},
            claim_token_hash="a" * 64,
            claim_token_hash_prefix="a" * 16,
            completion_json={"summary": {"reason": "worker_failed", "error_type": "TimeoutError"}},
        ),
        SimpleNamespace(
            id=774,
            run_key="generated-crawler:sensor:script-74:run-774:status-ready",
            script_id=74,
            latest_run_id=774,
            automation_kind="sensor",
            automation_status="sensor_candidate",
            deployment_status="ready_for_review",
            trigger="trial_ready_sensor",
            request_status="failed",
            completion_status="failed",
            completed_at=now - timedelta(minutes=2),
            claim_count=2,
            request_json={"candidate": {"url": "https://private.example/wait"}},
            claim_token_hash="b" * 64,
            claim_token_hash_prefix="b" * 16,
            completion_json={"summary": {"reason": "runtime_error", "error_type": "RuntimeError"}},
        ),
        SimpleNamespace(
            id=775,
            run_key="generated-crawler:repair:script-75:run-775:status-needs_repair",
            script_id=75,
            latest_run_id=775,
            automation_kind="repair",
            automation_status="repair_candidate",
            deployment_status="needs_repair",
            trigger="validation_blockers_present",
            request_status="failed",
            completion_status="failed",
            completed_at=now - timedelta(hours=2),
            claim_count=1,
            request_json={"candidate": {"url": "https://private.example/schema"}},
            claim_token_hash="c" * 64,
            claim_token_hash_prefix="c" * 16,
            completion_json={
                "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-metadata-v1",
                "summary": {"reason": "schema_validation_failed", "error_type": "ValidationError"},
            },
        ),
        SimpleNamespace(
            id=776,
            run_key="generated-crawler:schedule:script-76:run-776:status-active",
            script_id=76,
            latest_run_id=776,
            automation_kind="schedule",
            automation_status="schedule_candidate",
            deployment_status="active",
            trigger="active_script_periodic_run",
            request_status="failed",
            completion_status="failed",
            completed_at=now - timedelta(hours=3),
            claim_count=3,
            request_json={"candidate": {"url": "https://private.example/exhausted"}},
            claim_token_hash="d" * 64,
            claim_token_hash_prefix="d" * 16,
            completion_json={"summary": {"reason": "worker_failed", "error_type": "TimeoutError"}},
        ),
        SimpleNamespace(
            id=777,
            automation_kind="repair",
            request_status="failed",
            completion_status="failed",
            completed_at=now - timedelta(hours=4),
            claim_count=1,
            completion_json={"summary": {"reason": "worker_failed"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_retry_backoff_profile(
        db,
        limit=4,
        max_retry_count=3,
        initial_backoff_seconds=300,
        max_backoff_seconds=1800,
        now=now,
    )

    assert db.committed is False
    assert result == {
        "profile": "airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1",
        "source": "generated_crawler_automation_requests",
        "request_limit": 4,
        "failed_request_count": 4,
        "failed_sample_truncated": True,
        "observed_at": "2026-05-21T12:00:00+00:00",
        "retry_policy": {
            "reference_model": "airflow_retry_exponential_backoff_and_argo_retry_strategy",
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
        },
        "retry_status_counts": {
            "manual_review_required": 1,
            "retry_exhausted": 1,
            "retry_ready": 1,
            "retry_waiting": 1,
        },
        "automation_kind_counts": {"repair": 1, "schedule": 2, "sensor": 1},
        "failure_reason_counts": {"runtime_error": 1, "schema_validation_failed": 1, "worker_failed": 2},
        "retry_ready_count": 1,
        "retry_waiting_count": 1,
        "retry_exhausted_count": 1,
        "manual_review_required_count": 1,
        "backoff_bucket_counts": {"lt_5m": 0, "5m_to_1h": 1, "1h_to_6h": 0, "gte_6h": 0},
        "retry_candidate_profiles": [
            {
                "request_id": 773,
                "run_key": "generated-crawler:schedule:script-73:run-773:status-active",
                "script_id": 73,
                "latest_run_id": 773,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "failed",
                "completion_status": "failed",
                "completed_at": "2026-05-21T11:30:00+00:00",
                "claim_count": 1,
                "failure_reason": "worker_failed",
                "dead_lettered": False,
                "backoff_seconds": 300,
                "retry_ready_at": "2026-05-21T11:35:00+00:00",
                "retry_after_seconds": 0,
                "retry_status": "retry_ready",
                "retry_action": "manual_requeue_candidate",
            },
            {
                "request_id": 774,
                "run_key": "generated-crawler:sensor:script-74:run-774:status-ready",
                "script_id": 74,
                "latest_run_id": 774,
                "automation_kind": "sensor",
                "automation_status": "sensor_candidate",
                "deployment_status": "ready_for_review",
                "trigger": "trial_ready_sensor",
                "request_status": "failed",
                "completion_status": "failed",
                "completed_at": "2026-05-21T11:58:00+00:00",
                "claim_count": 2,
                "failure_reason": "runtime_error",
                "dead_lettered": False,
                "backoff_seconds": 600,
                "retry_ready_at": "2026-05-21T12:08:00+00:00",
                "retry_after_seconds": 480,
                "retry_status": "retry_waiting",
                "retry_action": "wait_for_backoff",
            },
            {
                "request_id": 775,
                "run_key": "generated-crawler:repair:script-75:run-775:status-needs_repair",
                "script_id": 75,
                "latest_run_id": 775,
                "automation_kind": "repair",
                "automation_status": "repair_candidate",
                "deployment_status": "needs_repair",
                "trigger": "validation_blockers_present",
                "request_status": "failed",
                "completion_status": "failed",
                "completed_at": "2026-05-21T10:00:00+00:00",
                "claim_count": 1,
                "failure_reason": "schema_validation_failed",
                "dead_lettered": False,
                "backoff_seconds": 300,
                "retry_ready_at": "2026-05-21T10:05:00+00:00",
                "retry_after_seconds": 0,
                "retry_status": "manual_review_required",
                "retry_action": "manual_review_before_requeue",
            },
            {
                "request_id": 776,
                "run_key": "generated-crawler:schedule:script-76:run-776:status-active",
                "script_id": 76,
                "latest_run_id": 776,
                "automation_kind": "schedule",
                "automation_status": "schedule_candidate",
                "deployment_status": "active",
                "trigger": "active_script_periodic_run",
                "request_status": "failed",
                "completion_status": "failed",
                "completed_at": "2026-05-21T09:00:00+00:00",
                "claim_count": 3,
                "failure_reason": "worker_failed",
                "dead_lettered": False,
                "backoff_seconds": 1200,
                "retry_ready_at": "2026-05-21T09:20:00+00:00",
                "retry_after_seconds": 0,
                "retry_status": "retry_exhausted",
                "retry_action": "manual_review_before_requeue",
            },
        ],
        "execution_policy": {"launch_crawler": False, "read_only": True, "retry_request": False},
        "limitations": [
            "read_only_retry_backoff_profile",
            "bounded_failed_sample",
            "not_full_ledger_scan",
            "not_retry_operation",
            "not_requeue_operation",
            "not_request_claim",
            "not_worker_lease",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_airflow_dag",
            "not_argo_workflow",
            "not_auto_script_promotion",
            "request_json_not_returned",
            "raw_urls_not_returned",
            "raw_worker_identity_not_returned",
            "raw_script_source_not_returned",
            "claim_token_hash_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "https://private.example" not in dumped
    assert "raw-worker" not in dumped
    assert "secret" not in dumped
    assert "a" * 64 not in dumped
    assert "b" * 64 not in dumped
    assert "c" * 64 not in dumped
    assert "d" * 64 not in dumped


def test_generated_crawler_automation_request_retry_backoff_profile_filters_by_automation_kind() -> None:
    rows = [
        SimpleNamespace(
            id=778,
            automation_kind="schedule",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 11, 30, tzinfo=timezone.utc),
            claim_count=1,
            completion_json={"summary": {"reason": "worker_failed"}},
        ),
        SimpleNamespace(
            id=779,
            automation_kind="repair",
            request_status="failed",
            completion_status="failed",
            completed_at=datetime(2026, 5, 21, 11, 30, tzinfo=timezone.utc),
            claim_count=1,
            completion_json={"summary": {"reason": "worker_failed"}},
        ),
    ]
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: rows})
    service = GeneratedScriptRunService()

    result = service.generated_crawler_automation_request_retry_backoff_profile(
        db,
        limit=20,
        automation_kind=" repair ",
        now=datetime(2026, 5, 21, 12, 0, tzinfo=timezone.utc),
    )

    assert db.committed is False
    assert result["automation_kind_filter"] == "repair"
    assert result["failed_request_count"] == 1
    assert result["automation_kind_counts"] == {"repair": 1}
    assert result["retry_status_counts"] == {"retry_ready": 1}
    assert result["execution_policy"] == {
        "launch_crawler": False,
        "read_only": True,
        "retry_request": False,
        "automation_kind_filter": "repair",
    }


def test_generated_crawler_automation_request_retry_backoff_profile_rejects_invalid_policy_without_querying() -> None:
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
            service.generated_crawler_automation_request_retry_backoff_profile(db, **kwargs)
        except ValueError as exc:
            assert str(exc) == message
        else:
            raise AssertionError("expected ValueError")

    assert db.queries == []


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


def test_preview_next_generated_crawler_automation_request_returns_oldest_pending_without_mutation() -> None:
    schedule_row = SimpleNamespace(
        id=731,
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
        id=732,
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

    result = service.preview_next_generated_crawler_automation_request(db, automation_kind=" repair ")

    assert db.committed is False
    assert schedule_row.request_status == "pending"
    assert repair_row.request_status == "pending"
    assert repair_row.claimed_by_worker is None
    assert repair_row.claim_token_hash is None
    assert result == {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-preview-v1",
        "source": "generated_crawler_automation_requests",
        "preview_result": "pending_request_available",
        "request_id": 732,
        "automation_kind_filter": "repair",
        "request": {
            "request_id": 732,
            "run_key": "generated-crawler:repair:script-36:run-606:status-needs_repair",
            "script_id": 36,
            "latest_run_id": 606,
            "automation_kind": "repair",
            "automation_status": "repair_candidate",
            "deployment_status": "needs_repair",
            "trigger": "validation_blockers_present",
            "request_status": "pending",
            "requested_at": "2026-05-21T09:00:00+00:00",
        },
        "execution_policy": {"launch_crawler": False, "read_only": True, "automation_kind_filter": "repair"},
        "limitations": [
            "read_only_claim_next_preview",
            "bounded_pending_scan",
            "not_request_claim",
            "not_worker_lease",
            "not_claim_token_creation",
            "not_crawler_execution",
            "not_schedule_daemon",
            "not_workflow_runtime",
            "not_worker_heartbeat_loop",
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


def test_preview_next_generated_crawler_automation_request_returns_no_pending_without_commit() -> None:
    row = SimpleNamespace(
        id=735,
        request_status="failed",
        automation_kind="repair",
        requested_at=datetime(2026, 5, 21, 9, 0, tzinfo=timezone.utc),
    )
    db = _GeneratedAutomationRequestDb({GeneratedCrawlerAutomationRequest: [row]})
    service = GeneratedScriptRunService()

    result = service.preview_next_generated_crawler_automation_request(db, automation_kind="repair")

    assert db.committed is False
    assert row.request_status == "failed"
    assert result["preview_result"] == "no_pending_request"
    assert result["request_id"] is None
    assert result["automation_kind_filter"] == "repair"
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
        "result_sink": "generated_script_run_benchmarks",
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
                "name": "generated_script_run_benchmarks",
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
        profile_json={},
        generation_json={},
        evaluation_json={},
        registration_json={},
        lineage_json={},
        created_at=None,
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
        result_json={},
        created_at=None,
    )
    run_query = SimpleNamespace(filter=lambda *_args: SimpleNamespace(one_or_none=lambda: row))
    benchmark_query = SimpleNamespace(
        filter=lambda *_args: SimpleNamespace(order_by=lambda *_args: SimpleNamespace(all=lambda: [benchmark]))
    )
    prompt = SimpleNamespace(
        id=99,
        run_id=77,
        stage="profile",
        prompt_key="webarchiver.site_profile",
        prompt_version="2026-05-11.1",
        schema_name="webarchiver_site_profile",
        instructions="profile prompt",
        response_schema_json={},
        created_at=None,
    )
    prompt_query = SimpleNamespace(
        filter=lambda *_args: SimpleNamespace(order_by=lambda *_args: SimpleNamespace(all=lambda: [prompt]))
    )

    def query(model):
        if model.__name__ == "GeneratedScriptRun":
            return run_query
        if model.__name__ == "GeneratedScriptRunPrompt":
            return prompt_query
        return benchmark_query

    db = SimpleNamespace(query=query)

    service = GeneratedScriptRunService()

    result = service.get_generated_script_run(db, 77)

    assert result["id"] == 77
    assert result["benchmarks"][0]["id"] == 88
    assert result["prompts"][0]["id"] == 99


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


def test_generated_script_run_summary_reads_generated_spec_compiled_plan_quality_metadata() -> None:
    created_at = datetime(2026, 5, 17, 18, 30, tzinfo=timezone.utc)
    comparable_spec = {
        "spec_version": "generated-spec-v1",
        "route_spec": {"routes": [{"name": "article", "matcher_style": "route_package"}]},
        "extraction_spec": {
            "record_type": "article",
            "key_fields": ["url"],
            "incremental_cursor_field": "updated_at",
        },
    }
    comparable_hash = hashlib.sha256(
        json.dumps(comparable_spec, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    rows = [
        SimpleNamespace(
            id=91,
            script_id=21,
            provider="claude",
            pipeline_stage="evaluate",
            status="generated_spec",
            model="gpt-5.5",
            provider_id="aixj_vip1",
            provider_name="aixj_vip",
            wire_api="responses",
            acceptance_status="needs_review",
            acceptance_reason="manual_review_required",
            generation_json={
                "source_stage": "generate_spec",
                "generated_spec": {"spec_version": "generated-spec-v1", "site_profile": {"site_name": "Example"}},
                "generated_spec_review_summary": {
                    "spec_version": "generated-spec-v1",
                    "record_type": "article",
                    "route_count": 1,
                    "route_matcher_styles": ["route_package"],
                    "capability_status": "allowed",
                    "record_identity": {
                        "key_fields": ["url"],
                        "incremental_cursor_field": "updated_at",
                    },
                    "workflow_graph": {
                        "step_count": 3,
                        "fetch_step_count": 1,
                        "browser_step_count": 0,
                        "extraction_step_count": 1,
                        "link_step_count": 0,
                        "emit_step_count": 1,
                        "fallback_strategy": "none",
                    },
                },
                "generated_spec_comparable": comparable_spec,
                "script_name": "generated_spec_article",
                "script_path": "scripts/generated/generated_spec_article.py",
                "compiled_script_plan": {
                    "extraction_schema": {
                        "record_type": "article",
                        "fields": [
                            {"name": "url", "field_type": "url", "required": True},
                            {"name": "title", "field_type": "string", "required": True},
                        ],
                        "key_fields": ["url"],
                        "field_quality_expectations": [
                            {
                                "field": "title",
                                "quality_expectations": ["non-empty", "not a nav label"],
                                "evidence_selectors": ["h1", "article [data-title]"],
                                "evidence_required": True,
                            }
                        ],
                    },
                    "template_hints": {
                        "generated_spec_save_policy": {
                            "useful_information": ["article title", "canonical URL"],
                            "template_noise": ["navigation"],
                            "evidence_requirements": ["source URL"],
                            "raw_capture_policy": "optional",
                        },
                        "generated_spec_field_quality_expectations": [
                            {
                                "field": "title",
                                "quality_expectations": ["non-empty", "not a nav label"],
                                "evidence_selectors": ["h1", "article [data-title]"],
                                "evidence_required": True,
                            }
                        ],
                        "generated_spec_browser_action_plan": [
                            {
                                "step": "open-listing",
                                "capability": "browser_navigate",
                                "tool_name": "browser.navigate",
                                "action": "navigate",
                                "target": "https://example.com/articles",
                                "observation": "Confirm the listing is visible before extracting links",
                                "acceptance": "Article list is visible",
                            },
                            {
                                "step": "extract-proof",
                                "capability": "browser_screenshot",
                                "tool_name": "browser.screenshot",
                                "action": "screenshot",
                                "target": "main.article",
                                "acceptance": "Screenshot shows article body",
                            },
                        ],
                        "generated_spec_selector_artifacts": [
                            {
                                "field": "title",
                                "primary_selector": "h1.article-title",
                                "fallback_selectors": ["article h1", "meta[property='og:title']"],
                                "dom_region": "main",
                                "selector_fingerprint": "selector-hash-title",
                                "confidence_threshold": 0.72,
                                "relocation_strategy": "adaptive",
                            },
                            {
                                "field": "author",
                                "primary_selector": ".byline",
                                "fallback_selectors": [],
                                "dom_region": "article",
                                "selector_fingerprint": "selector-hash-author",
                                "confidence_threshold": 0.8,
                                "relocation_strategy": "manual_review",
                            },
                        ],
                    },
                },
            },
            evaluation_json={},
            created_at=created_at,
            samples_json=[],
        )
    ]
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.list_generated_script_runs(db, limit=5)

    assert result["runs"][0]["extraction_schema_summary"] == {
        "record_type": "article",
        "field_count": 2,
        "key_fields": ["url"],
        "required_fields": ["url", "title"],
    }
    assert result["runs"][0]["save_policy_summary"] == {
        "useful_information_count": 2,
        "template_noise_count": 1,
        "evidence_requirement_count": 1,
        "raw_capture_policy": "optional",
    }
    assert result["runs"][0]["field_quality_summary"] == {
        "field_count": 1,
        "fields": ["title"],
        "quality_expectation_count": 2,
        "evidence_selector_count": 2,
        "evidence_required_count": 1,
    }
    assert result["runs"][0]["browser_action_summary"] == {
        "action_count": 2,
        "tool_names": ["browser.navigate", "browser.screenshot"],
        "capabilities": ["browser_navigate", "browser_screenshot"],
        "observation_count": 1,
    }
    assert result["runs"][0]["selector_artifact_summary"] == {
        "artifact_count": 2,
        "field_count": 2,
        "fields": ["title", "author"],
        "dom_regions": ["main", "article"],
        "relocation_strategies": ["adaptive", "manual_review"],
        "fallback_selector_count": 2,
        "selector_fingerprint_count": 2,
        "average_confidence_threshold": 0.76,
    }
    assert "h1.article-title" not in json.dumps(result["runs"][0]["selector_artifact_summary"])
    assert "meta[property='og:title']" not in json.dumps(result["runs"][0]["selector_artifact_summary"])
    assert result["runs"][0]["generated_spec_manifest_summary"] == {
        "profile": "airbyte-inspired-generated-spec-manifest-summary-v1",
        "source": "generation_json.generated_spec",
        "spec_version": "generated-spec-v1",
        "manifest_hash": comparable_hash,
        "record_type": "article",
        "route_count": 1,
        "route_matcher_styles": ["route_package"],
        "capability_status": "allowed",
        "record_identity": {
            "key_fields": ["url"],
            "incremental_cursor_field": "updated_at",
        },
        "workflow_graph": {
            "step_count": 3,
            "fetch_step_count": 1,
            "browser_step_count": 0,
            "extraction_step_count": 1,
            "link_step_count": 0,
            "emit_step_count": 1,
            "fallback_strategy": "none",
        },
        "comparable_spec_available": True,
        "review_summary_available": True,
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


@pytest.mark.parametrize(
    ("method_name", "profile"),
    [
        ("validation_outcome_scorecard", "whylogs-inspired-generated-validation-profile-v1"),
        ("saved_information_scorecard", "unstructured-inspired-generated-saved-information-profile-v1"),
        (
            "usefulness_pressure_profile",
            "langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1",
        ),
        ("quality_improvement_profile", "whylogs-evidently-inspired-generated-quality-improvement-profile-v1"),
        ("selector_drift_scorecard", "scrapling-inspired-generated-selector-drift-scorecard-v1"),
        ("selector_robustness_scorecard", "robula-scrapling-inspired-generated-selector-robustness-profile-v1"),
        ("browser_escalation_scorecard", "stagehand-browser-use-inspired-browser-escalation-profile-v1"),
        ("ai_call_usage_scorecard", "openai-responses-generated-ai-call-usage-scorecard-v1"),
        (
            "prompt_model_evaluation_scorecard",
            "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1",
        ),
        (
            "prompt_model_rollback_advisory_preview",
            "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1",
        ),
        ("repair_readiness_scorecard", "guardrails-instructor-inspired-generated-repair-readiness-profile-v1"),
        ("generated_repair_plan", "guardrails-instructor-inspired-generated-repair-plan-v1"),
        (
            "promotion_readiness_profile",
            "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1",
        ),
    ],
)
def test_generated_run_scorecards_report_input_run_limit_and_truncation(
    method_name: str,
    profile: str,
) -> None:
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

    result = getattr(service, method_name)(db, limit=2)

    assert captured_limits == [3]
    assert result["profile"] == profile
    assert result["input_run_limit"] == 2
    assert result["input_run_count"] == 2
    assert result["input_run_truncated"] is True


def test_browser_trace_readiness_profile_aggregates_trace_evidence_without_raw_artifacts() -> None:
    rows = [
        _run_with_generation({"script_name": "browser_generated", "script_path": "scripts/generated/browser.py"}),
        _run_with_generation({"script_name": "no_trace_generated", "script_path": "scripts/generated/no_trace.py"}),
    ]
    rows[0].id = 101
    rows[0].script_id = 51
    rows[0].evaluation_json = {
        "trial_results": [
            {
                "url": "https://private.example.com/secret",
                "browser_action_trace": [
                    {"tool_name": "browser.click", "action": "click", "target": "button.secret", "status": "ok"},
                    {
                        "tool_name": "browser.wait",
                        "action": "wait",
                        "target": "#secret-ready",
                        "status": "failed",
                        "error_kind": "timeout",
                        "dom_snapshot": "<html>secret</html>",
                    },
                ],
            }
        ]
    }
    rows[1].id = 102
    rows[1].script_id = 52
    rows[1].evaluation_json = {"trial_results": [{"url": "https://private.example.com/no-trace"}]}
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.browser_trace_readiness_profile(db, limit=25)

    assert result == {
        "profile": "playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1",
        "source": "generated_script_runs.browser_trace_summary",
        "input_run_count": 2,
        "profiled_run_count": 1,
        "unprofiled_run_count": 1,
        "trace_ready_run_count": 0,
        "failed_trace_run_count": 1,
        "action_count_total": 2,
        "failed_action_count_total": 1,
        "traced_trial_count_total": 1,
        "trial_count_total": 1,
        "trace_coverage_rate": 0.5,
        "traced_trial_coverage_rate": 1.0,
        "readiness_counts": {"trace_failed_actions": 1, "trace_missing": 1},
        "tool_profile_limit": 10,
        "tool_profile_count": 2,
        "tool_profile_total_count": 2,
        "tool_profile_truncated": False,
        "tool_profiles": [
            {"tool_name": "browser.click", "run_count": 1},
            {"tool_name": "browser.wait", "run_count": 1},
        ],
        "action_profile_limit": 10,
        "action_profile_count": 2,
        "action_profile_total_count": 2,
        "action_profile_truncated": False,
        "action_profiles": [{"action": "click", "run_count": 1}, {"action": "wait", "run_count": 1}],
        "run_profile_limit": 10,
        "run_profile_count": 1,
        "run_profile_total_count": 1,
        "run_profile_truncated": False,
        "run_profiles": [
            {
                "run_id": 101,
                "script_id": 51,
                "trace_readiness_status": "trace_failed_actions",
                "trial_count": 1,
                "traced_trial_count": 1,
                "action_count": 2,
                "failed_action_count": 1,
                "tool_count": 2,
                "action_name_count": 2,
                "failed_actions_preview_count": 1,
                "trace_digest_prefix": result["run_profiles"][0]["trace_digest_prefix"],
                "raw_trace_persisted": False,
                "raw_dom_snapshot_persisted": False,
                "raw_url_returned": False,
            }
        ],
        "trace_artifact_contract": {
            "source_profile": "playwright-stagehand-inspired-browser-action-trace-summary-v1",
            "future_artifact_kind": "browser_trace_bundle_or_dom_snapshot_artifact",
            "artifact_key_reference": "generated_run_id_plus_trace_digest_prefix",
            "raw_trace_persisted": False,
            "raw_dom_snapshot_persisted": False,
            "raw_screenshot_persisted": False,
        },
        "limitations": [
            "compact_profile_only",
            "recent_runs_only",
            "bounded_run_profiles",
            "not_playwright_trace_zip_store",
            "not_dom_snapshot_store",
            "not_screenshot_store",
            "not_artifact_writer",
            "not_functional_correctness_decision",
            "not_crawler_execution",
            "not_auto_script_promotion",
            "raw_urls_not_returned",
            "raw_trace_not_returned",
            "raw_dom_snapshot_not_returned",
            "raw_screenshots_not_returned",
            "raw_script_source_not_returned",
        ],
        "input_run_limit": 25,
        "input_run_truncated": False,
    }
    dumped = json.dumps(result)
    assert "private.example.com" not in dumped
    assert "button.secret" not in dumped
    assert "#secret-ready" not in dumped
    assert "<html>secret</html>" not in dumped


def test_selector_drift_scorecard_aggregates_artifacts_and_relocation_without_raw_selectors() -> None:
    rows = [
        _run_with_generation(
            {
                "stage": "generate",
                "template_hints": {
                    "generated_spec_selector_artifacts": [
                        {
                            "field": "title",
                            "primary_selector": "h1.secret-title",
                            "fallback_selectors": [".secret-title"],
                            "dom_region": "main",
                            "selector_fingerprint": "fp-title",
                            "confidence_threshold": 0.8,
                            "relocation_strategy": "scrapling_similarity",
                        },
                        {
                            "field": "author",
                            "primary_selector": ".secret-author",
                            "fallback_selectors": [],
                            "dom_region": "main",
                            "confidence_threshold": 0.6,
                            "relocation_strategy": "fallback_chain",
                        },
                    ]
                },
            }
        ),
        _run_with_generation({"stage": "generate"}),
    ]
    rows[0].id = 101
    rows[0].evaluation_json = {
        "stage": "evaluate",
        "trial_results": [
            {
                "url": "https://example.com/must-not-leak",
                "selector_relocation_evidence": [
                    {
                        "field": "title",
                        "decision": "accepted",
                        "best_similarity": 0.91,
                        "candidate_count": 3,
                        "raw_text": "Launch Notes must not leak",
                    },
                    {
                        "field": "author",
                        "decision": "needs_review",
                        "best_similarity": 0.47,
                        "candidate_count": 2,
                    },
                ],
            }
        ],
    }
    rows[1].id = 102
    rows[1].evaluation_json = {
        "stage": "evaluate",
        "trial_results": [
            {
                "result": {
                    "selector_relocation_evidence": [
                        {
                            "field": "title",
                            "decision": "rejected",
                            "best_similarity": 0.72,
                            "candidate_count": 1,
                        }
                    ]
                }
            }
        ],
    }
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.selector_drift_scorecard(db, limit=25)

    assert result == {
        "profile": "scrapling-inspired-generated-selector-drift-scorecard-v1",
        "source": "generated_script_runs.selector_artifact_summary_and_selector_relocation_summary",
        "input_run_limit": 25,
        "input_run_count": 2,
        "input_run_truncated": False,
        "profiled_run_count": 2,
        "selector_artifact_run_count": 1,
        "selector_artifact_count": 2,
        "selector_artifact_field_count": 2,
        "selector_fingerprint_count": 1,
        "fallback_selector_count": 1,
        "relocation_run_count": 2,
        "relocation_trial_count": 2,
        "relocation_evidence_count": 3,
        "candidate_count_total": 6,
        "decision_counts": {"accepted": 1, "needs_review": 1, "rejected": 1},
        "similarity_buckets": {
            "high_gte_0_85": 1,
            "medium_gte_0_50": 1,
            "low_lt_0_50": 1,
            "missing": 0,
        },
        "accepted_count": 1,
        "needs_review_count": 1,
        "rejected_count": 1,
        "field_profile_limit": 10,
        "field_profile_count": 2,
        "field_profile_total_count": 2,
        "field_profile_truncated": False,
        "field_profiles": [
            {
                "field": "title",
                "artifact_run_count": 1,
                "relocation_run_count": 2,
                "relocation_evidence_count": 2,
            },
            {
                "field": "author",
                "artifact_run_count": 1,
                "relocation_run_count": 1,
                "relocation_evidence_count": 1,
            },
        ],
        "limitations": [
            "compact_scorecard_only",
            "not_selector_relocation_runtime",
            "not_auto_selector_promotion",
            "raw_selectors_not_returned",
            "raw_dom_not_returned",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
        ],
    }
    dumped = json.dumps(result)
    assert "h1.secret-title" not in dumped
    assert ".secret-author" not in dumped
    assert "https://example.com/must-not-leak" not in dumped
    assert "Launch Notes must not leak" not in dumped


def test_selector_robustness_scorecard_lints_artifacts_without_raw_selectors() -> None:
    rows = [
        _run_with_generation(
            {
                "stage": "generate",
                "template_hints": {
                    "generated_spec_selector_artifacts": [
                        {
                            "field": "title",
                            "primary_selector": "main article h1",
                            "fallback_selectors": ["meta[property='og:title']"],
                            "dom_region": "main",
                            "selector_fingerprint": "fp-title",
                            "confidence_threshold": 0.85,
                            "relocation_strategy": "scrapling_similarity",
                        },
                        {
                            "field": "price",
                            "primary_selector": "/html/body/div[1]/section/div[2]/span",
                            "fallback_selectors": [],
                            "dom_region": "main",
                            "confidence_threshold": 0.4,
                            "relocation_strategy": "manual_review",
                        },
                        {
                            "field": "author",
                            "primary_selector": ".css-1234 .jsx-9876 .author",
                            "fallback_selectors": [".byline"],
                            "selector_fingerprint": "fp-author",
                            "confidence_threshold": 0.75,
                            "relocation_strategy": "fallback_chain",
                        },
                    ]
                },
            }
        )
    ]
    rows[0].id = 201
    query = SimpleNamespace(order_by=lambda *_args: SimpleNamespace(limit=lambda limit: SimpleNamespace(all=lambda: rows)))
    db = SimpleNamespace(query=lambda _model: query)
    service = GeneratedScriptRunService()

    result = service.selector_robustness_scorecard(db, limit=25)

    assert result["profile"] == "robula-scrapling-inspired-generated-selector-robustness-profile-v1"
    assert result["profiled_run_count"] == 1
    assert result["selector_artifact_count"] == 3
    assert result["robust_artifact_count"] == 1
    assert result["risk_counts"] == {
        "absolute_xpath_selector": 1,
        "dynamic_token_selector": 1,
        "low_confidence_threshold": 1,
        "missing_dom_region": 1,
        "missing_fallback_selector": 1,
        "missing_selector_fingerprint": 1,
        "positional_selector": 1,
    }
    assert result["field_profiles"][0]["field"] == "price"
    dumped = json.dumps(result)
    assert "/html/body/div" not in dumped
    assert "meta[property='og:title']" not in dumped
    assert ".css-1234" not in dumped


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
