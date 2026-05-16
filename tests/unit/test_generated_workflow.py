from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
from webarchiver.generated_workflow import generate_extractor, generate_script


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
