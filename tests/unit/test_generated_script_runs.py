from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from webarchiver.application.generated_runs import (
    GeneratedScriptRunService,
    record_generated_script_run,
    serialize_generated_script_run,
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
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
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
                    }
                },
            },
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
                    "status": "needs_review",
                    "reason": "benchmark_expectations_failed",
                },
                "created_at": "2026-05-11T14:15:00+00:00",
            }
        ]
    }
