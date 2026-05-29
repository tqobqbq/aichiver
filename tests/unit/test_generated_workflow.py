import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
from webarchiver.application.generated_workflow import build_evaluation_repair_feedback
from webarchiver.db.models import GeneratedScriptRun
from webarchiver.ai.script_generator import generate_extractor, generate_script


def test_generated_workflow_exists() -> None:
    workflow = GeneratedScriptWorkflow()
    assert workflow is not None


def test_generated_workflow_rejects_empty_samples_before_provider_calls() -> None:
    provider = MagicMock()
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        analyze_domain_fn=MagicMock(),
        generate_script_fn=MagicMock(),
        register_generated_script_fn=MagicMock(),
        record_generated_run_fn=MagicMock(),
    )

    try:
        workflow.create_and_optionally_trial(MagicMock(), samples=[])
    except ValueError as exc:
        assert str(exc) == "samples must include at least one sample"
    else:
        raise AssertionError("expected ValueError")

    provider.summarize_page.assert_not_called()
    provider.evaluate.assert_not_called()


def test_generated_workflow_rejects_non_string_sample_urls_before_provider_calls() -> None:
    provider = MagicMock()
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        analyze_domain_fn=MagicMock(),
        generate_script_fn=MagicMock(),
        register_generated_script_fn=MagicMock(),
        record_generated_run_fn=MagicMock(),
    )

    try:
        workflow.create_and_optionally_trial(MagicMock(), samples=[{"url": 7}])
    except ValueError as exc:
        assert str(exc) == "samples must include string url values"
    else:
        raise AssertionError("expected ValueError")

    provider.summarize_page.assert_not_called()
    provider.evaluate.assert_not_called()


def test_generated_workflow_runs_provider_call_gate_before_llm_stages() -> None:
    provider = MagicMock()
    provider.summarize_page.side_effect = [
        {"summary": "one", "content_type": "text/html", "language": "en", "topics": [], "risk_flags": [], "confidence": 0.9},
        {"summary": "two", "content_type": "text/html", "language": "en", "topics": [], "risk_flags": [], "confidence": 0.8},
    ]
    provider.evaluate.return_value = {"provider": "claude", "stage": "evaluate", "trial_results": []}
    script = SimpleNamespace(id=7, status=SimpleNamespace(value="draft"))
    gate = MagicMock()
    db = MagicMock()
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(return_value={"script_path": "/tmp/generated.py", "script_name": "generated"}),
        register_generated_script_fn=MagicMock(return_value=script),
        record_generated_run_fn=MagicMock(return_value=SimpleNamespace(id=44)),
    )

    workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/1"}, {"url": "https://example.com/2"}],
        summarize_samples=True,
        provider_call_gate_fn=gate,
    )

    assert [call_args.args for call_args in gate.call_args_list] == [
        (db, "summarize_page"),
        (db, "summarize_page"),
        (db, "profile"),
        (db, "generate"),
    ]
    assert provider.summarize_page.call_count == 2
    provider.evaluate.assert_called_once()


def test_generated_workflow_runs_trials_without_workspace_id() -> None:
    provider = MagicMock()
    archive_service = MagicMock()
    archive_service.capture_url_with_script.return_value = {"capture_id": 11, "capture_kind": "get"}
    db = MagicMock()
    script = SimpleNamespace(id=7, status=SimpleNamespace(value="draft"))

    def evaluate(*, archive_service, db, script_id: int, trial_urls: list[str] | None) -> dict:
        return {
            "trial_results": [
                archive_service.capture_url_with_script(db, url=url, script_id=script_id)
                for url in (trial_urls or [])
            ]
        }

    provider.evaluate.side_effect = evaluate
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=archive_service,
        analyze_domain_fn=MagicMock(return_value={}),
        generate_script_fn=MagicMock(return_value={"script_path": "/tmp/generated.py", "script_name": "generated"}),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={"example.com": "generated/generated.py"}),
    )
    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        apex_domain="example.com",
        trial_urls=["https://example.com/article"],
    )

    assert result["evaluation"]["trial_results"] == [{"capture_id": 11, "capture_kind": "get"}]
    archive_service.capture_url_with_script.assert_called_once_with(
        db,
        url="https://example.com/article",
        script_id=7,
    )


def test_generated_workflow_keeps_legacy_generate_extractor_alias() -> None:
    assert generate_extractor is generate_script


def test_generated_workflow_surfaces_acceptance_and_lineage() -> None:
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "trial_count": 1,
        "successful_trials": 1,
        "failed_trials": 0,
        "trial_results": [{"url": "https://example.com/1", "success": True}],
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=7, status=SimpleNamespace(value="trial"))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(
            return_value={
                "stage": "profile",
                "provider": "claude",
                "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
            }
        ),
        generate_script_fn=MagicMock(
            return_value={
                "stage": "generate",
                "script_path": "/tmp/generated.py",
                "script_name": "generated",
                "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
            }
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
    )

    result = workflow.create_and_optionally_trial(
        MagicMock(),
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/1"],
    )

    assert result["provider"] == "claude"
    assert result["pipeline_stage"] == "evaluate"
    assert result["acceptance"] == {"status": "accepted", "reason": "all_trials_succeeded"}
    assert result["lineage"] == {"model": "gpt-5.5", "provider_id": "codex_local"}


def test_generated_workflow_persists_run_evidence_and_returns_run_id() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    persisted_run = GeneratedScriptRun(id=34)
    record_generated_run_fn = MagicMock(return_value=persisted_run)
    record_ai_call_quota_ledger_fn = MagicMock()
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(
            return_value={
                "stage": "profile",
                "provider": "claude",
                "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
            }
        ),
        generate_script_fn=MagicMock(
            return_value={
                "stage": "generate",
                "script_name": "generated",
                "script_path": "/tmp/generated.py",
                "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
            }
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
        record_ai_call_quota_ledger_fn=record_ai_call_quota_ledger_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/1"],
    )

    assert result["run_id"] == 34
    record_generated_run_fn.assert_called_once_with(
        db,
        script_id=12,
        samples=[{"url": "https://example.com"}],
        profile=result["profile"],
        generation=result["generation"],
        evaluation=result["evaluation"],
        registration=result["registration"],
        provider="claude",
        pipeline_stage="evaluate",
        acceptance={"status": "accepted", "reason": "all_trials_succeeded"},
        lineage={"model": "gpt-5.5", "provider_id": "codex_local"},
    )
    record_ai_call_quota_ledger_fn.assert_called_once_with(db, [persisted_run], commit=False)


def test_generated_workflow_surfaces_runtime_capability_evidence_at_run_level() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    runtime_policy = {
        "runtime_policy_version": "2026-05-16.1",
        "runtime_capabilities": ["requests_fetch"],
        "non_runtime_capabilities": ["schema_declaration"],
        "runtime_capability_mapping": [
            {"generated_capability": "http_get", "runtime_capability": "requests_fetch"},
            {"generated_capability": "schema_declaration", "runtime_capability": None},
        ],
        "runtime_capability_decision": {"decision": "allow", "requested_capabilities": ["requests_fetch"]},
    }
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(
            return_value={
                "stage": "generate",
                "script_name": "generated",
                "script_path": "/tmp/generated.py",
                "capability_policy": runtime_policy,
            }
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/1"],
    )

    assert result["runtime_capability_evidence"] == {
        "runtime_policy_version": "2026-05-16.1",
        "runtime_capabilities": ["requests_fetch"],
        "non_runtime_capabilities": ["schema_declaration"],
        "runtime_capability_mapping": runtime_policy["runtime_capability_mapping"],
        "runtime_capability_decision": runtime_policy["runtime_capability_decision"],
    }
    assert record_generated_run_fn.call_args.kwargs["generation"]["runtime_capability_evidence"] == result[
        "runtime_capability_evidence"
    ]


def test_generated_workflow_summarizes_samples_before_profile_and_persists_evidence() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.summarize_page.return_value = {
        "provider": "claude",
        "stage": "summarize_page",
        "status": "summarized",
        "summary": "A launch announcement.",
        "content_type": "article",
        "language": "en",
        "topics": ["launch"],
        "risk_flags": [],
        "confidence": 0.82,
        "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
        "prompt": {
            "key": "webarchiver.page_summary",
            "version": "2026-05-11.1",
            "stage": "summarize_page",
            "schema_name": "webarchiver_page_summary",
            "instructions": "summarize prompt",
            "response_schema": {"type": "object"},
        },
    }
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    analyze_domain_fn = MagicMock(
        return_value={
            "stage": "profile",
            "provider": "claude",
            "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
        }
    )
    generate_script_fn = MagicMock(
        return_value={
            "stage": "generate",
            "script_name": "generated",
            "script_path": "/tmp/generated.py",
            "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
        }
    )
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=analyze_domain_fn,
        generate_script_fn=generate_script_fn,
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/launch", "title": "Launch"}],
        trial_urls=["https://example.com/launch"],
        summarize_samples=True,
    )

    enriched_samples = [
        {
            "url": "https://example.com/launch",
            "title": "Launch",
            "ai_summary": {
                "summary": "A launch announcement.",
                "content_type": "article",
                "language": "en",
                "topics": ["launch"],
                "risk_flags": [],
                "confidence": 0.82,
            },
        }
    ]
    provider.summarize_page.assert_called_once_with({"url": "https://example.com/launch", "title": "Launch"})
    analyze_domain_fn.assert_called_once_with(provider, enriched_samples)
    generate_script_fn.assert_called_once_with(provider, result["profile"], enriched_samples)
    assert result["sample_summaries"] == [provider.summarize_page.return_value]
    assert result["lineage"] == {"model": "gpt-5.5", "provider_id": "codex_local"}
    record_generated_run_fn.assert_called_once_with(
        db,
        script_id=12,
        samples=enriched_samples,
        sample_summaries=[provider.summarize_page.return_value],
        profile=result["profile"],
        generation=result["generation"],
        evaluation=result["evaluation"],
        registration=result["registration"],
        provider="claude",
        pipeline_stage="evaluate",
        acceptance={"status": "accepted", "reason": "all_trials_succeeded"},
        lineage={"model": "gpt-5.5", "provider_id": "codex_local"},
    )


def test_generated_workflow_adds_site_structure_to_html_samples_before_model_calls() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    analyze_domain_fn = MagicMock(
        return_value={
            "stage": "profile",
            "provider": "claude",
            "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
        }
    )
    generate_script_fn = MagicMock(
        return_value={
            "stage": "generate",
            "script_name": "generated",
            "script_path": "/tmp/generated.py",
            "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
        }
    )
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=analyze_domain_fn,
        generate_script_fn=generate_script_fn,
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )
    html = """
    <article class="post"><h1>Launch</h1></article>
    <article class="post"><h1>Follow-up</h1></article>
    <a rel="next" href="/page/2">Next</a>
    """

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/thread/1", "html": html}],
        trial_urls=["https://example.com/thread/1"],
    )

    model_samples = analyze_domain_fn.call_args.args[1]
    site_structure = model_samples[0]["site_structure"]
    assert site_structure["dom"]["tag_counts"]["article"] == 2
    assert site_structure["repeated_blocks"] == [{"selector_hint": ".post", "count": 2}]
    assert site_structure["pagination"]["has_next_link"] is True
    generate_script_fn.assert_called_once_with(provider, result["profile"], model_samples)
    assert record_generated_run_fn.call_args.kwargs["samples"] == model_samples


def test_generated_workflow_uses_benchmark_dataset_urls_when_trial_urls_absent() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "trial_results": [],
        "acceptance": {"status": "not_evaluated", "reason": "no_trial_urls"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    benchmark_service = MagicMock()
    benchmark_service.get_dataset_cases.return_value = [
        {"url": "https://example.com/article/1", "expected_capture_kind": None, "metadata": None},
        {"url": "https://example.com/article/2", "expected_capture_kind": None, "metadata": None},
    ]
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={}),
        generate_script_fn=MagicMock(return_value={"stage": "generate", "script_name": "generated", "script_path": "/tmp/generated.py"}),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=MagicMock(return_value=SimpleNamespace(id=34)),
        benchmark_dataset_service=benchmark_service,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        benchmark_dataset_id=7,
    )

    benchmark_service.get_dataset_cases.assert_called_once_with(db, dataset_id=7)
    provider.evaluate.assert_called_once()
    assert provider.evaluate.call_args.kwargs["trial_urls"] == [
        "https://example.com/article/1",
        "https://example.com/article/2",
    ]
    assert result["benchmark_dataset_id"] == 7
    assert result["evaluation"]["benchmark_dataset_id"] == 7


def test_generated_workflow_scores_benchmark_dataset_expectations() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "successful_trials": 1,
        "failed_trials": 0,
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "result": {"capture_kind": "post", "capture_id": 11},
            }
        ],
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    benchmark_service = MagicMock()
    benchmark_service.get_dataset_cases.return_value = [
        {
            "url": "https://example.com/article/1",
            "expected_capture_kind": "get",
            "metadata": {"kind": "article"},
        }
    ]
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={}),
        generate_script_fn=MagicMock(return_value={"stage": "generate", "script_name": "generated", "script_path": "/tmp/generated.py"}),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
        benchmark_dataset_service=benchmark_service,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        benchmark_dataset_id=7,
    )

    benchmark_service.get_dataset_cases.assert_called_once_with(db, dataset_id=7)
    assert provider.evaluate.call_args.kwargs["trial_urls"] == ["https://example.com/article/1"]
    assert result["acceptance"] == {"status": "needs_review", "reason": "benchmark_expectations_failed"}
    assert result["evaluation"]["benchmark_score"]["failed"] == 1
    assert result["evaluation"]["trial_results"][0]["benchmark_expectation"]["passed"] is False
    assert record_generated_run_fn.call_args.kwargs["acceptance"] == {
        "status": "needs_review",
        "reason": "benchmark_expectations_failed",
    }


def test_generated_workflow_can_compile_generated_spec_for_trial_path() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.generate_spec.return_value = {
        "stage": "generate_spec",
        "status": "generated_spec",
        "generated_spec": {"spec_version": "generated-spec-v1"},
        "review_summary": {"record_type": "article"},
        "comparable_spec": {"spec_version": "generated-spec-v1", "route_spec": {"routes": []}},
        "compiled_script_plan": {
            "script_name": "generated_spec_example",
            "transport": "webarchiver.capture.requests_capture.fetch_url",
            "script_tables": ["generated_spec_example_article_records"],
            "template_hints": {"generated_spec_version": "generated-spec-v1"},
        },
        "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
    }
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    generate_script_from_plan_fn = MagicMock(
        return_value={"script_path": "/tmp/generated_spec_example.py", "script_name": "generated_spec_example"}
    )
    generate_script_fn = MagicMock()
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(
            return_value={
                "stage": "profile",
                "provider": "claude",
                "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
            }
        ),
        generate_script_fn=generate_script_fn,
        generate_script_from_plan_fn=generate_script_from_plan_fn,
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/article/1"}],
        trial_urls=["https://example.com/article/1"],
        use_generated_spec=True,
    )

    provider.generate_spec.assert_called_once_with(
        profile=result["profile"],
        samples=[{"url": "https://example.com/article/1"}],
    )
    generate_script_fn.assert_not_called()
    generate_script_from_plan_fn.assert_called_once_with(provider.generate_spec.return_value["compiled_script_plan"])
    assert result["generated_spec"] == {"spec_version": "generated-spec-v1"}
    assert result["generated_spec_review_summary"] == {"record_type": "article"}
    assert result["generation"]["stage"] == "generate"
    assert result["generation"]["source_stage"] == "generate_spec"
    assert record_generated_run_fn.call_args.kwargs["generation"]["generated_spec"] == {
        "spec_version": "generated-spec-v1"
    }
    assert record_generated_run_fn.call_args.kwargs["generation"]["generated_spec_comparable"] == {
        "spec_version": "generated-spec-v1",
        "route_spec": {"routes": []},
    }


def test_generated_workflow_forwards_max_repair_attempts_and_surfaces_repair_evidence() -> None:
    """Workflow must thread ``max_repair_attempts`` into ``generate_spec`` and
    surface the resulting repair evidence on the response payload."""

    db = MagicMock()
    provider = MagicMock()
    provider.generate_spec.return_value = {
        "stage": "generate_spec",
        "status": "generated_spec",
        "generated_spec": {"spec_version": "generated-spec-v1"},
        "review_summary": {"record_type": "article"},
        "comparable_spec": {"spec_version": "generated-spec-v1"},
        "compiled_script_plan": {
            "script_name": "generated_spec_example",
            "transport": "webarchiver.capture.requests_capture.fetch_url",
            "script_tables": [],
            "template_hints": {},
        },
        "lineage": {"model": "gpt-5.5"},
        "repair_attempts": [
            {
                "attempt": 1,
                "status": "invalid",
                "error_count": 1,
                "errors": [{"path": "save_policy", "message": "useful_information empty", "type": "value_error"}],
                "repair_instructions": ["Add save_policy.useful_information"],
            }
        ],
        "repair_attempts_used": 1,
    }
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile", "provider": "claude", "lineage": {}}),
        generate_script_fn=MagicMock(),
        generate_script_from_plan_fn=MagicMock(
            return_value={"script_path": "/tmp/x.py", "script_name": "generated_spec_example"}
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/article/1"}],
        trial_urls=["https://example.com/article/1"],
        use_generated_spec=True,
        max_repair_attempts=2,
    )

    provider.generate_spec.assert_called_once_with(
        profile=result["profile"],
        samples=[{"url": "https://example.com/article/1"}],
        max_repair_attempts=2,
    )
    assert result["generated_spec_repair_attempts_used"] == 1
    assert result["generated_spec_repair_attempts"][0]["attempt"] == 1
    persisted_generation = record_generated_run_fn.call_args.kwargs["generation"]
    assert persisted_generation["generated_spec_repair_summary"] == {
        "profile": "guardrails-instructor-inspired-generated-spec-repair-summary-v1",
        "source": "generated_spec_validation",
        "repair_attempt_count": 1,
        "repair_attempts_used": 1,
        "status_counts": {"invalid": 1},
        "limitations": [
            "compact_summary_only",
            "not_raw_validation_errors",
            "not_raw_repair_instructions",
            "not_raw_prompt_or_completion",
        ],
    }
    persisted_text = json.dumps(persisted_generation["generated_spec_repair_summary"])
    assert "useful_information empty" not in persisted_text
    assert "Add save_policy.useful_information" not in persisted_text


def test_generated_workflow_rejects_negative_max_repair_attempts() -> None:
    workflow = GeneratedScriptWorkflow(provider=MagicMock(), archive_service=MagicMock())
    with pytest.raises(ValueError):
        workflow.create_and_optionally_trial(
            MagicMock(),
            samples=[{"url": "https://example.com/x"}],
            max_repair_attempts=-1,
        )


def test_generated_workflow_emits_browser_escalation_recommendation_when_requests_only_misses_schema_fields() -> None:
    """When the AI's requests-only script captures successfully but fails the
    declared extraction schema, the workflow must surface a structured hint
    that the next iteration should run in ``selective_render`` mode."""

    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "needs_review", "reason": "schema_validation_failures"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    runtime_policy = {
        "runtime_policy_version": "2026-05-16.1",
        "runtime_capabilities": ["requests_fetch", "extract_structured"],
        "non_runtime_capabilities": [],
        "runtime_capability_mapping": [],
        "runtime_capability_decision": {
            "decision": "allow",
            "runtime_mode": "requests_only",
            "recommended_mode": "requests_only",
            "requested_capabilities": ["requests_fetch", "extract_structured"],
        },
    }
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(
            return_value={
                "stage": "generate",
                "script_name": "generated",
                "script_path": "/tmp/generated.py",
                "capability_policy": runtime_policy,
            }
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/1"],
    )

    recommendation = result.get("browser_escalation_recommendation")
    assert recommendation is not None
    assert recommendation["profile"] == "stagehand-browser-use-inspired-browser-escalation-recommendation-v1"
    assert recommendation["current_runtime_mode"] == "requests_only"
    assert recommendation["recommended_runtime_mode"] == "selective_render"
    assert recommendation["trigger"] == "schema_validation_failures"
    assert "advisory_only" in recommendation["limitations"]
    persisted_evaluation = record_generated_run_fn.call_args.kwargs["evaluation"]
    assert persisted_evaluation["browser_escalation_summary"] == {
        "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
        "source": "generated_workflow.browser_escalation_recommendation",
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


def test_generated_workflow_does_not_emit_browser_escalation_when_acceptance_is_accepted() -> None:
    """When all schema fields are populated the workflow must not emit an
    escalation recommendation (avoid noise / unnecessary escalations)."""

    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(
            return_value={
                "stage": "generate",
                "script_name": "generated",
                "script_path": "/tmp/generated.py",
                "capability_policy": {
                    "runtime_capabilities": ["requests_fetch"],
                    "runtime_capability_decision": {
                        "decision": "allow",
                        "runtime_mode": "requests_only",
                    },
                },
            }
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=MagicMock(return_value=SimpleNamespace(id=34)),
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/1"],
    )

    assert "browser_escalation_recommendation" not in result


def test_build_evaluation_repair_feedback_aggregates_failed_fields_without_raw_values() -> None:
    """The helper must produce a compact feedback dict suitable for feeding
    back into ``generate_spec``: no raw URLs, no raw field values, just
    aggregated counts + summary."""

    evaluation = {
        "trial_results": [
            {
                "url": "https://example.com/a/1",
                "success": True,
                "result": {"capture_id": 1},
                "script_validation_report": {
                    "field_fill_rate": {"url": 1.0, "title": 1.0, "body": 0.0},
                    "average_fill_rate": 0.667,
                },
                "failed_schema_fields": ["body"],
            },
            {
                "url": "https://example.com/a/2",
                "success": True,
                "result": {"capture_id": 2},
                "script_validation_report": {
                    "field_fill_rate": {"url": 1.0, "title": 0.0, "body": 0.0},
                    "average_fill_rate": 0.333,
                },
                "failed_schema_fields": ["title", "body"],
            },
        ],
        "acceptance": {"status": "needs_review", "reason": "schema_validation_failures"},
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["profile"] == "guardrails-instructor-inspired-generated-evaluation-repair-feedback-v1"
    assert feedback["trial_count"] == 2
    assert feedback["schema_failed_trial_count"] == 2
    assert feedback["failed_schema_fields"] == ["body", "title"]  # body fails 2x, title 1x; sorted by count desc
    assert feedback["failed_schema_field_counts"] == {"body": 2, "title": 1}
    assert feedback["mean_average_fill_rate"] == pytest.approx(0.5, abs=0.001)
    assert feedback["acceptance_status"] == "needs_review"
    assert feedback["acceptance_reason"] == "schema_validation_failures"
    # Compact: no raw URLs / field values
    payload_text = repr(feedback)
    assert "https://" not in payload_text
    assert "compact_feedback_only" in feedback["limitations"]


def test_build_evaluation_repair_feedback_returns_none_when_no_validation_evidence() -> None:
    evaluation = {
        "trial_results": [
            {"url": "https://example.com/x", "success": True, "result": {"capture_id": 1}}
        ]
    }
    assert build_evaluation_repair_feedback(evaluation) is None


def test_build_evaluation_repair_feedback_returns_none_when_schema_fields_pass() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://example.com/x",
                "success": True,
                "result": {"capture_id": 1},
                "script_validation_report": {
                    "field_fill_rate": {"url": 1.0, "title": 1.0},
                    "average_fill_rate": 1.0,
                },
                "failed_schema_fields": [],
            }
        ],
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }

    assert build_evaluation_repair_feedback(evaluation) is None


def test_build_evaluation_repair_feedback_aggregates_runtime_failures_without_raw_values() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://secret.example/private/a",
                "success": False,
                "error_kind": "TimeoutError",
                "error": "must-not-copy",
            },
            {
                "url": "https://secret.example/private/b",
                "success": False,
                "error_kind": "TimeoutError",
                "error": "must-not-copy-either",
            },
            {
                "url": "https://secret.example/private/c",
                "success": False,
                "error": "must-not-copy-generic",
            },
        ],
        "acceptance": {"status": "needs_review", "reason": "trial_failed"},
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["runtime_failed_trial_count"] == 3
    assert feedback["runtime_failure_profiles"] == [
        {
            "error_kind": "TimeoutError",
            "failure_count": 2,
            "instruction": "Stabilize navigation, request timeouts, retries, or browser waits before extraction.",
        },
        {
            "error_kind": "trial_failed",
            "failure_count": 1,
            "instruction": "Repair generated script runtime execution before refining extraction fields.",
        },
    ]
    assert feedback["acceptance_reason"] == "trial_failed"
    payload_text = json.dumps(feedback)
    assert "https://secret.example" not in payload_text
    assert "must-not-copy" not in payload_text
    assert "not_raw_error_text" in feedback["limitations"]


def test_build_evaluation_repair_feedback_normalizes_raw_like_runtime_error_kinds() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://secret.example/private/a",
                "success": False,
                "error_kind": "https://secret.example/private/a TimeoutError stack frame must-not-copy",
                "error": "must-not-copy",
            }
        ],
        "acceptance": {"status": "needs_review", "reason": "trial_failed"},
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["runtime_failure_profiles"] == [
        {
            "error_kind": "runtime_error",
            "failure_count": 1,
            "instruction": "Repair generated script runtime execution before refining extraction fields.",
        }
    ]
    payload_text = json.dumps(feedback)
    assert "https://secret.example" not in payload_text
    assert "must-not-copy" not in payload_text


def test_build_evaluation_repair_feedback_normalizes_raw_like_acceptance_reason() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://secret.example/private/a",
                "success": False,
                "error_kind": "RuntimeError",
                "error": "must-not-copy",
            }
        ],
        "acceptance": {
            "status": "needs_review",
            "reason": "trial failed for https://secret.example/private/a: must-not-copy",
        },
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["acceptance_status"] == "needs_review"
    assert feedback["acceptance_reason"] == "needs_review"
    payload_text = json.dumps(feedback)
    assert "https://secret.example" not in payload_text
    assert "must-not-copy" not in payload_text


def test_build_evaluation_repair_feedback_aggregates_benchmark_quality_failures_without_raw_values() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "benchmark_expectation": {
                    "passed": False,
                    "quality_expectations": [
                        {
                            "metric": "max_template_noise_ratio",
                            "expected": 0.25,
                            "actual": 0.61,
                            "passed": False,
                        },
                        {
                            "metric": "require_probably_readable",
                            "expected": True,
                            "actual": False,
                            "passed": False,
                        },
                    ],
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "benchmark_expectation": {
                    "passed": False,
                    "quality_expectations": [
                        {
                            "metric": "max_template_noise_ratio",
                            "expected": 0.25,
                            "actual": 0.58,
                            "passed": False,
                        }
                    ],
                },
            },
        ],
        "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["failed_schema_fields"] == []
    assert feedback["failed_quality_metrics"] == ["max_template_noise_ratio", "require_probably_readable"]
    assert feedback["failed_quality_metric_counts"] == {
        "max_template_noise_ratio": 2,
        "require_probably_readable": 1,
    }
    assert feedback["benchmark_failed_trial_count"] == 2
    assert feedback["quality_repair_hints"] == [
        {
            "metric": "max_template_noise_ratio",
            "failure_count": 2,
            "target": "readable_text_extraction.readability_signal.template_noise_ratio",
            "instruction": "Filter navigation, sidebar, footer, and repeated template text before saving readable content.",
        },
        {
            "metric": "require_probably_readable",
            "failure_count": 1,
            "target": "readable_text_extraction.readability_signal.is_probably_readable",
            "instruction": (
                "Change selectors or save policy to capture reader-like main content instead of "
                "navigation or template text."
            ),
        },
    ]
    assert feedback["save_policy_repair_directives"] == {
        "profile": "crawl4ai-readability-inspired-generated-save-policy-repair-v1",
        "source": "benchmark_quality_failures",
        "failed_metrics": ["max_template_noise_ratio", "require_probably_readable"],
        "save_policy_updates": {
            "useful_information": [
                "reader-like main content",
                "structured records declared by the extraction schema",
            ],
            "template_noise": [
                "navigation",
                "sidebar",
                "footer",
                "related links",
                "comments",
                "advertising",
                "repeated site chrome",
            ],
        },
        "selector_strategy": {
            "prefer": ["article", "main", "[role=main]", "content-specific containers"],
            "avoid": ["nav", "header", "footer", "aside", "comment", "related", "sponsored"],
        },
        "browser_escalation_signals": {"rendered_content_required": True},
        "limitations": [
            "directive_only",
            "not_automatic_runtime_change",
            "not_raw_benchmark_values",
            "not_raw_urls",
        ],
    }
    payload_text = repr(feedback)
    assert "https://" not in payload_text
    assert "0.61" not in payload_text
    assert "0.58" not in payload_text
    assert "0.25" not in payload_text


def test_build_evaluation_repair_feedback_aggregates_benchmark_schema_failures_without_raw_values() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://example.com/article/1",
                "success": True,
                "benchmark_expectation": {
                    "passed": False,
                    "schema_field_expectations": [
                        {
                            "field": "author",
                            "required": True,
                            "actual": "raw author value must not leak",
                            "passed": False,
                            "confidence_threshold": 0.9,
                            "actual_confidence": 0.2,
                            "confidence_passed": False,
                            "provenance_selector": ".byline",
                            "actual_provenance": ".footer",
                            "provenance_passed": False,
                        },
                        {
                            "field": "published_at",
                            "required": True,
                            "actual": "",
                            "passed": False,
                        },
                    ],
                },
            },
            {
                "url": "https://example.com/article/2",
                "success": True,
                "benchmark_expectation": {
                    "passed": False,
                    "schema_field_expectations": [
                        {
                            "field": "author",
                            "required": True,
                            "actual": None,
                            "passed": False,
                        }
                    ],
                },
            },
        ],
        "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["failed_schema_fields"] == []
    assert feedback["failed_benchmark_schema_fields"] == ["author", "published_at"]
    assert feedback["failed_benchmark_schema_field_counts"] == {"author": 2, "published_at": 1}
    assert feedback["benchmark_schema_failed_trial_count"] == 2
    assert feedback["benchmark_confidence_failure_count"] == 1
    assert feedback["benchmark_provenance_failure_count"] == 1
    assert feedback["benchmark_schema_repair_hints"] == [
        {
            "field": "author",
            "failure_count": 2,
            "target": "result.fields.author",
            "instruction": "Populate the benchmark-required field and align confidence/provenance evidence before saving.",
        },
        {
            "field": "published_at",
            "failure_count": 1,
            "target": "result.fields.published_at",
            "instruction": "Populate the benchmark-required field and align confidence/provenance evidence before saving.",
        },
    ]
    assert "benchmark schema field gates" in feedback["summary"]
    payload_text = repr(feedback)
    assert "https://" not in payload_text
    assert "raw author value" not in payload_text
    assert ".byline" not in payload_text
    assert ".footer" not in payload_text
    assert "0.9" not in payload_text


def test_build_evaluation_repair_feedback_aggregates_benchmark_examples_without_raw_values() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://secret.example/private/a",
                "success": True,
                "benchmark_expectation": {
                    "passed": False,
                    "example_expectations": {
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
                                "digest_prefix": "1111111111111111",
                                "source": "wanted_examples",
                            },
                            {
                                "field": "body",
                                "digest_prefix": "2222222222222222",
                                "source": "wanted_examples",
                            },
                        ],
                        "negative_example_profiles": [
                            {
                                "field": "body",
                                "digest_prefix": "3333333333333333",
                                "source": "negative_examples",
                            }
                        ],
                        "field_example_profiles": [
                            {
                                "field": "author",
                                "digest_prefix": "4444444444444444",
                                "source": "field_examples",
                            }
                        ],
                    },
                },
            }
        ],
        "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["benchmark_example_failed_trial_count"] == 1
    assert feedback["example_repair_directives"] == {
        "profile": "autoscraper-inspired-generated-example-repair-v1",
        "source": "benchmark_example_expectations",
        "wanted_example_count": 2,
        "negative_example_count": 1,
        "field_example_count": 1,
        "field_count": 3,
        "fields": ["author", "body", "title"],
        "wanted_example_profiles": [
            {"field": "title", "digest_prefix": "1111111111111111", "source": "wanted_examples"},
            {"field": "body", "digest_prefix": "2222222222222222", "source": "wanted_examples"},
        ],
        "negative_example_profiles": [
            {"field": "body", "digest_prefix": "3333333333333333", "source": "negative_examples"}
        ],
        "field_example_profiles": [
            {"field": "author", "digest_prefix": "4444444444444444", "source": "field_examples"}
        ],
        "instruction": (
            "Use benchmark wanted/negative example fingerprints to refine selector artifacts and save policy "
            "for these fields without copying template text."
        ),
        "limitations": [
            "compact_example_fingerprints_only",
            "not_raw_example_values",
            "not_raw_urls",
            "not_selector_model",
        ],
    }
    payload_text = json.dumps(feedback)
    assert "https://secret.example" not in payload_text
    assert "Private" not in payload_text
    assert "not_raw_example_values" in payload_text
    assert "0.2" not in payload_text


def test_build_evaluation_repair_feedback_aggregates_selector_drift_without_raw_values() -> None:
    evaluation = {
        "trial_results": [
            {
                "url": "https://secret.example/private/a",
                "success": True,
                "selector_relocation_evidence": [
                    {
                        "field": "title",
                        "decision": "accepted",
                        "best_similarity": 0.93,
                        "candidate_count": 1,
                        "selector": "h1.private-title",
                    },
                    {
                        "field": "title",
                        "decision": "needs_review",
                        "best_similarity": 0.62,
                        "candidate_count": 3,
                        "text": "Raw relocated title must not leak",
                    },
                ],
            },
            {
                "url": "https://secret.example/private/b",
                "success": True,
                "result": {
                    "selector_relocation_evidence": [
                        {
                            "field": "author",
                            "decision": "rejected",
                            "best_similarity": 0.41,
                            "candidate_count": 2,
                            "dom": "<span>Raw author must not leak</span>",
                        }
                    ]
                },
            },
        ],
        "acceptance": {"status": "needs_review", "reason": "selector_drift"},
    }

    feedback = build_evaluation_repair_feedback(evaluation)

    assert feedback is not None
    assert feedback["selector_drift_failed_trial_count"] == 2
    assert feedback["selector_drift_repair_directives"] == {
        "profile": "scrapling-robula-inspired-generated-selector-drift-repair-v1",
        "source": "selector_relocation_evidence",
        "relocation_evidence_count": 2,
        "field_count": 2,
        "fields": ["author", "title"],
        "candidate_count_total": 5,
        "decision_counts": {"needs_review": 1, "rejected": 1},
        "similarity_buckets": {
            "high_gte_0_85": 0,
            "medium_gte_0_50": 1,
            "low_lt_0_50": 1,
            "missing": 0,
        },
        "field_profiles": [
            {"field": "author", "relocation_evidence_count": 1},
            {"field": "title", "relocation_evidence_count": 1},
        ],
        "instruction": (
            "Repair Generated Spec selector artifacts for fields with needs_review or rejected relocation "
            "evidence before changing unrelated extraction logic."
        ),
        "limitations": [
            "compact_selector_drift_only",
            "not_selector_relocation_runtime",
            "not_auto_selector_promotion",
            "raw_selectors_not_returned",
            "raw_dom_not_returned",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
        ],
    }
    payload_text = json.dumps(feedback)
    assert "h1.private-title" not in payload_text
    assert "Raw relocated title" not in payload_text
    assert "Raw author" not in payload_text
    assert "https://secret.example" not in payload_text
    assert "selector drift" in feedback["summary"]


def test_generated_workflow_attaches_evaluation_repair_feedback_when_validation_failures_present() -> None:
    """Workflow must expose ``evaluation_repair_feedback`` on the result whenever
    the evaluation produced schema-validation reports, so operators can feed it
    back into the next ``generate_spec`` call without rebuilding the structure."""

    db = MagicMock()
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "trial_results": [
            {
                "url": "https://example.com/x",
                "success": True,
                "result": {"capture_id": 1},
                "script_validation_report": {
                    "field_fill_rate": {"url": 1.0, "title": 0.0},
                    "average_fill_rate": 0.5,
                },
                "failed_schema_fields": ["title"],
            }
        ],
        "acceptance": {"status": "needs_review", "reason": "schema_validation_failures"},
    }
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(
            return_value={
                "stage": "generate",
                "script_name": "generated",
                "script_path": "/tmp/generated.py",
                "capability_policy": {
                    "runtime_capabilities": ["requests_fetch"],
                    "runtime_capability_decision": {
                        "decision": "allow",
                        "runtime_mode": "requests_only",
                    },
                },
            }
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=MagicMock(return_value=SimpleNamespace(id=34)),
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/x"],
    )

    feedback = result.get("evaluation_repair_feedback")
    assert feedback is not None
    assert feedback["failed_schema_fields"] == ["title"]
    assert feedback["mean_average_fill_rate"] == 0.5


def test_generated_workflow_retries_generated_spec_with_evaluation_repair_feedback() -> None:
    db = MagicMock()
    provider = MagicMock()
    first_spec_payload = {
        "stage": "generate_spec",
        "status": "generated_spec",
        "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
        "review_summary": {"record_type": "article"},
        "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
        "compiled_script_plan": {
            "script_name": "generated_spec_initial",
            "transport": "webarchiver.capture.requests_capture.fetch_url",
            "script_tables": [],
            "template_hints": {},
        },
        "lineage": {"model": "gpt-5.5"},
    }
    repaired_spec_payload = {
        "stage": "generate_spec",
        "status": "generated_spec",
        "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
        "review_summary": {"record_type": "article", "repair": "schema_fields"},
        "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
        "compiled_script_plan": {
            "script_name": "generated_spec_repaired",
            "transport": "webarchiver.capture.requests_capture.fetch_url",
            "script_tables": [],
            "template_hints": {},
        },
        "lineage": {"model": "gpt-5.5"},
    }
    provider.generate_spec.side_effect = [first_spec_payload, repaired_spec_payload]
    first_evaluation = {
        "provider": "claude",
        "stage": "evaluate",
        "trial_results": [
            {
                "url": "https://example.com/x",
                "success": True,
                "result": {"capture_id": 1},
                "script_validation_report": {
                    "field_fill_rate": {"url": 1.0, "title": 0.0},
                    "average_fill_rate": 0.5,
                },
                "failed_schema_fields": ["title"],
            }
        ],
        "acceptance": {"status": "needs_review", "reason": "schema_validation_failures"},
    }
    repaired_evaluation = {
        "provider": "claude",
        "stage": "evaluate",
        "trial_results": [
            {
                "url": "https://example.com/x",
                "success": True,
                "result": {"capture_id": 2},
            }
        ],
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    provider.evaluate.side_effect = [first_evaluation, repaired_evaluation]
    scripts = [
        SimpleNamespace(id=12, status=SimpleNamespace(value="trial")),
        SimpleNamespace(id=13, status=SimpleNamespace(value="trial")),
    ]
    register_generated_script_fn = MagicMock(side_effect=scripts)
    generate_script_from_plan_fn = MagicMock(
        side_effect=[
            {"script_path": "/tmp/generated_initial.py", "script_name": "generated_spec_initial"},
            {"script_path": "/tmp/generated_repaired.py", "script_name": "generated_spec_repaired"},
        ]
    )
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    gate = MagicMock()
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(),
        generate_script_from_plan_fn=generate_script_from_plan_fn,
        register_generated_script_fn=register_generated_script_fn,
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/x"],
        use_generated_spec=True,
        max_repair_attempts=2,
        max_evaluation_repair_cycles=1,
        provider_call_gate_fn=gate,
    )

    assert [call_args.args for call_args in gate.call_args_list] == [
        (db, "profile"),
        (db, "generate_spec"),
        (db, "generate_spec_repair"),
    ]
    first_call, second_call = provider.generate_spec.call_args_list
    assert first_call.kwargs == {
        "profile": result["profile"],
        "samples": [{"url": "https://example.com"}],
        "max_repair_attempts": 2,
    }
    repair_feedback = result["evaluation_repair_attempts"][0]["previous_feedback"]
    assert second_call.kwargs == {
        "profile": result["profile"],
        "samples": [{"url": "https://example.com"}],
        "max_repair_attempts": 2,
        "previous_evaluation_failures": [repair_feedback],
    }
    assert provider.evaluate.call_count == 2
    assert register_generated_script_fn.call_count == 2
    assert generate_script_from_plan_fn.call_count == 2
    assert result["evaluation_repair_cycles_used"] == 1
    assert result["evaluation_repair_attempts"] == [
        {
            "attempt": 1,
            "previous_feedback": repair_feedback,
            "script_id": 13,
            "script_name": "generated_spec_repaired",
            "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        }
    ]
    assert result["evaluation"] == repaired_evaluation
    assert result["script_id"] == 13
    assert result["script_name"] == "generated_spec_repaired"
    assert result["generated_spec"] == {"spec_version": "generated-spec-v1", "attempt": 1}
    assert "evaluation_repair_feedback" not in result
    assert record_generated_run_fn.call_args.kwargs["script_id"] == 13
    persisted_evaluation = record_generated_run_fn.call_args.kwargs["evaluation"]
    assert persisted_evaluation["acceptance"] == repaired_evaluation["acceptance"]
    assert persisted_evaluation["evaluation_repair_summary"] == {
        "profile": "guardrails-instructor-inspired-evaluation-repair-summary-v1",
        "source": "evaluation_feedback",
        "repair_attempt_count": 1,
        "repair_cycle_count": 1,
        "acceptance_status_counts": {"accepted": 1},
        "limitations": [
            "compact_summary_only",
            "not_raw_evaluation_feedback",
            "not_raw_urls",
            "not_raw_field_values",
            "not_raw_prompt_or_completion",
        ],
    }
    persisted_text = json.dumps(persisted_evaluation["evaluation_repair_summary"])
    assert "previous_feedback" not in persisted_text
    assert "https://example.com" not in persisted_text


def test_generated_workflow_retries_generated_spec_with_benchmark_schema_repair_feedback() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.generate_spec.side_effect = [
        {
            "stage": "generate_spec",
            "status": "generated_spec",
            "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
            "review_summary": {"record_type": "article"},
            "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
            "compiled_script_plan": {
                "script_name": "generated_spec_initial",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": [],
                "template_hints": {},
            },
        },
        {
            "stage": "generate_spec",
            "status": "generated_spec",
            "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
            "review_summary": {"record_type": "article", "repair": "benchmark_schema_fields"},
            "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
            "compiled_script_plan": {
                "script_name": "generated_spec_repaired",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": [],
                "template_hints": {},
            },
        },
    ]
    provider.evaluate.side_effect = [
        {
            "provider": "claude",
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/x",
                    "success": True,
                    "result": {"capture_id": 1},
                    "benchmark_expectation": {
                        "passed": False,
                        "schema_field_expectations": [
                            {
                                "field": "author",
                                "actual": "must-not-leak",
                                "passed": False,
                                "confidence_passed": False,
                                "provenance_passed": False,
                            }
                        ],
                    },
                }
            ],
            "acceptance": {"status": "needs_review", "reason": "benchmark_expectations_failed"},
        },
        {
            "provider": "claude",
            "stage": "evaluate",
            "trial_results": [{"url": "https://example.com/x", "success": True, "result": {"capture_id": 2}}],
            "acceptance": {"status": "accepted", "reason": "benchmark_expectations_passed"},
        },
    ]
    scripts = [
        SimpleNamespace(id=12, status=SimpleNamespace(value="trial")),
        SimpleNamespace(id=13, status=SimpleNamespace(value="trial")),
    ]
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(),
        generate_script_from_plan_fn=MagicMock(
            side_effect=[
                {"script_path": "/tmp/generated_initial.py", "script_name": "generated_spec_initial"},
                {"script_path": "/tmp/generated_repaired.py", "script_name": "generated_spec_repaired"},
            ]
        ),
        register_generated_script_fn=MagicMock(side_effect=scripts),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=MagicMock(return_value=SimpleNamespace(id=34)),
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/x"],
        use_generated_spec=True,
        max_evaluation_repair_cycles=1,
    )

    repair_feedback = result["evaluation_repair_attempts"][0]["previous_feedback"]
    assert repair_feedback["failed_benchmark_schema_fields"] == ["author"]
    assert repair_feedback["benchmark_confidence_failure_count"] == 1
    assert repair_feedback["benchmark_provenance_failure_count"] == 1
    assert "must-not-leak" not in repr(repair_feedback)
    assert provider.generate_spec.call_args_list[1].kwargs["previous_evaluation_failures"] == [repair_feedback]
    assert provider.evaluate.call_count == 2
    assert result["script_id"] == 13
    assert result["evaluation"]["acceptance"] == {"status": "accepted", "reason": "benchmark_expectations_passed"}


def test_generated_workflow_retries_generated_spec_with_selector_drift_repair_feedback() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.generate_spec.side_effect = [
        {
            "stage": "generate_spec",
            "status": "generated_spec",
            "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
            "review_summary": {"record_type": "article"},
            "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
            "compiled_script_plan": {
                "script_name": "generated_spec_initial",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": [],
                "template_hints": {},
            },
        },
        {
            "stage": "generate_spec",
            "status": "generated_spec",
            "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
            "review_summary": {"record_type": "article", "repair": "selector_drift"},
            "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
            "compiled_script_plan": {
                "script_name": "generated_spec_selector_repaired",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": [],
                "template_hints": {},
            },
        },
    ]
    provider.evaluate.side_effect = [
        {
            "provider": "claude",
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/private/article",
                    "success": True,
                    "result": {
                        "capture_id": 1,
                        "selector_relocation_evidence": [
                            {
                                "field": "title",
                                "decision": "needs_review",
                                "best_similarity": 0.61,
                                "candidate_count": 4,
                                "selector": "h1.private-title",
                                "dom": "<h1>Raw title must not leak</h1>",
                            }
                        ],
                    },
                }
            ],
            "acceptance": {"status": "needs_review", "reason": "selector_drift"},
        },
        {
            "provider": "claude",
            "stage": "evaluate",
            "trial_results": [{"url": "https://example.com/private/article", "success": True, "result": {"capture_id": 2}}],
            "acceptance": {"status": "accepted", "reason": "selector_drift_repaired"},
        },
    ]
    scripts = [
        SimpleNamespace(id=12, status=SimpleNamespace(value="trial")),
        SimpleNamespace(id=13, status=SimpleNamespace(value="trial")),
    ]
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(),
        generate_script_from_plan_fn=MagicMock(
            side_effect=[
                {"script_path": "/tmp/generated_initial.py", "script_name": "generated_spec_initial"},
                {"script_path": "/tmp/generated_selector.py", "script_name": "generated_spec_selector_repaired"},
            ]
        ),
        register_generated_script_fn=MagicMock(side_effect=scripts),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=MagicMock(return_value=SimpleNamespace(id=34)),
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/private/article"],
        use_generated_spec=True,
        max_evaluation_repair_cycles=1,
    )

    repair_feedback = result["evaluation_repair_attempts"][0]["previous_feedback"]
    assert repair_feedback["selector_drift_failed_trial_count"] == 1
    assert repair_feedback["selector_drift_repair_directives"]["fields"] == ["title"]
    assert repair_feedback["selector_drift_repair_directives"]["decision_counts"] == {"needs_review": 1}
    assert "h1.private-title" not in json.dumps(repair_feedback)
    assert "Raw title" not in json.dumps(repair_feedback)
    assert provider.generate_spec.call_args_list[1].kwargs["previous_evaluation_failures"] == [repair_feedback]
    assert provider.evaluate.call_count == 2
    assert result["script_id"] == 13
    assert result["evaluation"]["acceptance"] == {"status": "accepted", "reason": "selector_drift_repaired"}


def test_generated_workflow_passes_cumulative_evaluation_repair_feedback_across_cycles() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.generate_spec.side_effect = [
        {
            "stage": "generate_spec",
            "status": "generated_spec",
            "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
            "review_summary": {"record_type": "article"},
            "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 0},
            "compiled_script_plan": {
                "script_name": "generated_spec_initial",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": [],
                "template_hints": {},
            },
        },
        {
            "stage": "generate_spec",
            "status": "generated_spec",
            "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
            "review_summary": {"record_type": "article", "repair": "title"},
            "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 1},
            "compiled_script_plan": {
                "script_name": "generated_spec_repair_title",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": [],
                "template_hints": {},
            },
        },
        {
            "stage": "generate_spec",
            "status": "generated_spec",
            "generated_spec": {"spec_version": "generated-spec-v1", "attempt": 2},
            "review_summary": {"record_type": "article", "repair": "body"},
            "comparable_spec": {"spec_version": "generated-spec-v1", "attempt": 2},
            "compiled_script_plan": {
                "script_name": "generated_spec_repair_body",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": [],
                "template_hints": {},
            },
        },
    ]
    provider.evaluate.side_effect = [
        {
            "provider": "claude",
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/x",
                    "success": True,
                    "result": {"capture_id": 1},
                    "script_validation_report": {
                        "field_fill_rate": {"title": 0.0},
                        "average_fill_rate": 0.0,
                    },
                    "failed_schema_fields": ["title"],
                }
            ],
            "acceptance": {"status": "needs_review", "reason": "schema_validation_failures"},
        },
        {
            "provider": "claude",
            "stage": "evaluate",
            "trial_results": [
                {
                    "url": "https://example.com/x",
                    "success": True,
                    "result": {"capture_id": 2},
                    "script_validation_report": {
                        "field_fill_rate": {"body": 0.0},
                        "average_fill_rate": 0.0,
                    },
                    "failed_schema_fields": ["body"],
                }
            ],
            "acceptance": {"status": "needs_review", "reason": "schema_validation_failures"},
        },
        {
            "provider": "claude",
            "stage": "evaluate",
            "trial_results": [{"url": "https://example.com/x", "success": True, "result": {"capture_id": 3}}],
            "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        },
    ]
    scripts = [
        SimpleNamespace(id=12, status=SimpleNamespace(value="trial")),
        SimpleNamespace(id=13, status=SimpleNamespace(value="trial")),
        SimpleNamespace(id=14, status=SimpleNamespace(value="trial")),
    ]
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(),
        generate_script_from_plan_fn=MagicMock(
            side_effect=[
                {"script_path": "/tmp/generated_initial.py", "script_name": "generated_spec_initial"},
                {"script_path": "/tmp/generated_title.py", "script_name": "generated_spec_repair_title"},
                {"script_path": "/tmp/generated_body.py", "script_name": "generated_spec_repair_body"},
            ]
        ),
        register_generated_script_fn=MagicMock(side_effect=scripts),
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=MagicMock(return_value=SimpleNamespace(id=34)),
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/x"],
        use_generated_spec=True,
        max_evaluation_repair_cycles=2,
    )

    first_feedback = result["evaluation_repair_attempts"][0]["previous_feedback"]
    second_feedback = result["evaluation_repair_attempts"][1]["previous_feedback"]
    assert first_feedback["failed_schema_fields"] == ["title"]
    assert second_feedback["failed_schema_fields"] == ["body"]
    assert provider.generate_spec.call_args_list[1].kwargs["previous_evaluation_failures"] == [first_feedback]
    assert provider.generate_spec.call_args_list[2].kwargs["previous_evaluation_failures"] == [
        first_feedback,
        second_feedback,
    ]
    assert "https://example.com" not in json.dumps(
        provider.generate_spec.call_args_list[2].kwargs["previous_evaluation_failures"]
    )
    assert result["script_id"] == 14
    assert result["evaluation"]["acceptance"] == {"status": "accepted", "reason": "all_trials_succeeded"}


def test_generated_workflow_does_not_repair_generated_spec_when_schema_fields_pass() -> None:
    db = MagicMock()
    provider = MagicMock()
    provider.generate_spec.return_value = {
        "stage": "generate_spec",
        "status": "generated_spec",
        "generated_spec": {"spec_version": "generated-spec-v1"},
        "review_summary": {"record_type": "article"},
        "comparable_spec": {"spec_version": "generated-spec-v1"},
        "compiled_script_plan": {
            "script_name": "generated_spec_example",
            "transport": "webarchiver.capture.requests_capture.fetch_url",
            "script_tables": [],
            "template_hints": {},
        },
        "lineage": {"model": "gpt-5.5"},
    }
    accepted_evaluation = {
        "provider": "claude",
        "stage": "evaluate",
        "trial_results": [
            {
                "url": "https://example.com/x",
                "success": True,
                "result": {"capture_id": 1},
                "script_validation_report": {
                    "field_fill_rate": {"url": 1.0, "title": 1.0},
                    "average_fill_rate": 1.0,
                },
                "failed_schema_fields": [],
            }
        ],
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    provider.evaluate.return_value = accepted_evaluation
    script = SimpleNamespace(id=12, status=SimpleNamespace(value="trial"))
    register_generated_script_fn = MagicMock(return_value=script)
    generate_script_from_plan_fn = MagicMock(
        return_value={"script_path": "/tmp/generated.py", "script_name": "generated_spec_example"}
    )
    record_generated_run_fn = MagicMock(return_value=SimpleNamespace(id=34))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(return_value={"stage": "profile"}),
        generate_script_fn=MagicMock(),
        generate_script_from_plan_fn=generate_script_from_plan_fn,
        register_generated_script_fn=register_generated_script_fn,
        get_router_map_fn=MagicMock(return_value={}),
        record_generated_run_fn=record_generated_run_fn,
    )

    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/x"],
        use_generated_spec=True,
        max_evaluation_repair_cycles=2,
    )

    provider.generate_spec.assert_called_once_with(
        profile=result["profile"],
        samples=[{"url": "https://example.com"}],
    )
    provider.evaluate.assert_called_once()
    register_generated_script_fn.assert_called_once()
    generate_script_from_plan_fn.assert_called_once()
    assert "evaluation_repair_feedback" not in result
    assert "evaluation_repair_attempts" not in result
    assert result["evaluation"] == accepted_evaluation
    assert record_generated_run_fn.call_args.kwargs["script_id"] == 12
