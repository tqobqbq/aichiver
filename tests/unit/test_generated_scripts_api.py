from unittest.mock import MagicMock, patch

from webarchiver.api import routes_generated_scripts
from webarchiver.api.routes_generated_scripts import (
    create_benchmark_dataset,
    create_generated_script,
    get_generated_script_run,
    list_generated_scripts,
    list_generated_crawler_usefulness_pressure_profile,
    list_generated_repair_plan,
    list_promotion_readiness_profile,
    list_quality_improvement_profile,
    list_repair_readiness_scorecard,
    list_saved_information_scorecard,
    list_selector_drift_scorecard,
    list_selector_robustness_scorecard,
    list_structured_metadata_scorecard,
    list_validation_outcome_scorecard,
)
from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError


def test_generated_scripts_route_exists() -> None:
    assert callable(create_generated_script)
    assert callable(getattr(routes_generated_scripts, "list_generated_script_runs", None))
    assert callable(get_generated_script_run)
    assert callable(list_promotion_readiness_profile)
    assert callable(list_quality_improvement_profile)
    assert callable(list_generated_crawler_usefulness_pressure_profile)
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_content_near_duplicate_signature_profile", None))
    assert callable(
        getattr(routes_generated_scripts, "list_generated_crawler_content_near_duplicate_index_feed_readiness_profile", None)
    )
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_backlog_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_export_readiness_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_monitoring_change_evidence_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_export_capacity_plan", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_snapshot_manifest_plan", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_saved_field_coverage_plan", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_recurring_schedule_capacity_plan", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_monitoring_window_capacity_plan", None))
    assert callable(getattr(routes_generated_scripts, "list_browser_trace_readiness_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_monitoring_change_evidence_plan", None))
    assert callable(getattr(routes_generated_scripts, "list_structured_metadata_scorecard", None))
    assert callable(getattr(routes_generated_scripts, "list_selector_robustness_scorecard", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_deployment_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_automation_plan", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_recurring_schedule_readiness_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_automation_requests", None))
    assert callable(getattr(routes_generated_scripts, "record_generated_crawler_automation_requests", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_automation_request_health_profile", None))
    assert callable(
        getattr(routes_generated_scripts, "list_generated_crawler_automation_request_improvement_priority_profile", None)
    )
    assert callable(
        getattr(routes_generated_scripts, "list_generated_crawler_automation_request_repair_advisory_preview", None)
    )
    assert callable(
        getattr(routes_generated_scripts, "list_generated_crawler_automation_request_retry_backoff_profile", None)
    )
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_automation_request_dead_letter_review", None))
    assert callable(getattr(routes_generated_scripts, "requeue_failed_generated_crawler_automation_request", None))
    assert callable(getattr(routes_generated_scripts, "retry_requeue_failed_generated_crawler_automation_request", None))
    assert callable(getattr(routes_generated_scripts, "retry_requeue_ready_generated_crawler_automation_requests", None))
    assert callable(getattr(routes_generated_scripts, "claim_next_generated_crawler_automation_request", None))
    assert callable(getattr(routes_generated_scripts, "claim_generated_crawler_automation_request", None))
    assert callable(getattr(routes_generated_scripts, "heartbeat_generated_crawler_automation_request", None))
    assert callable(getattr(routes_generated_scripts, "complete_generated_crawler_automation_request", None))


def test_create_generated_script_passes_trial_urls_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"script_id": 3}

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        return_value=expected,
    ) as mock_create:
        result = create_generated_script(
            {
                "samples": [{"url": "https://example.com"}],
                "apex_domain": "Example.com",
                "trial_urls": ["https://example.com/article"],
            },
            db,
        )

    assert result == expected
    mock_create.assert_called_once_with(
        db,
        samples=[{"url": "https://example.com"}],
        suggested_script_name=None,
        apex_domain="example.com",
        trial_urls=["https://example.com/article"],
        benchmark_dataset_id=None,
        summarize_samples=False,
        use_generated_spec=False,
    )


def test_create_generated_script_passes_benchmark_dataset_id() -> None:
    db = MagicMock()
    expected = {"script_id": 3, "benchmark_dataset_id": 9}

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        return_value=expected,
    ) as mock_create:
        result = create_generated_script(
            {
                "samples": [{"url": "https://example.com"}],
                "benchmark_dataset_id": 9,
            },
            db,
        )

    assert result == expected
    mock_create.assert_called_once_with(
        db,
        samples=[{"url": "https://example.com"}],
        suggested_script_name=None,
        apex_domain=None,
        trial_urls=None,
        benchmark_dataset_id=9,
        summarize_samples=False,
        use_generated_spec=False,
    )


def test_create_generated_script_rejects_non_positive_benchmark_dataset_id_before_workflow() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial") as mock_create:
        try:
            create_generated_script(
                {
                    "samples": [{"url": "https://example.com"}],
                    "benchmark_dataset_id": 0,
                },
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "benchmark_dataset_id must be a positive integer"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_generated_script_passes_summarize_samples_flag() -> None:
    db = MagicMock()
    expected = {"script_id": 3, "sample_summaries": []}

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        return_value=expected,
    ) as mock_create:
        result = create_generated_script(
            {
                "samples": [{"url": "https://example.com"}],
                "summarize_samples": True,
            },
            db,
        )

    assert result == expected
    mock_create.assert_called_once_with(
        db,
        samples=[{"url": "https://example.com"}],
        suggested_script_name=None,
        apex_domain=None,
        trial_urls=None,
        benchmark_dataset_id=None,
        summarize_samples=True,
        use_generated_spec=False,
    )


def test_create_generated_script_passes_use_generated_spec_flag() -> None:
    db = MagicMock()
    expected = {"script_id": 3, "source_stage": "generated_spec"}

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        return_value=expected,
    ) as mock_create:
        result = create_generated_script(
            {
                "samples": [{"url": "https://example.com"}],
                "use_generated_spec": True,
            },
            db,
        )

    assert result == expected
    mock_create.assert_called_once_with(
        db,
        samples=[{"url": "https://example.com"}],
        suggested_script_name=None,
        apex_domain=None,
        trial_urls=None,
        benchmark_dataset_id=None,
        summarize_samples=False,
        use_generated_spec=True,
    )


def test_ai_call_usage_scorecard_route_uses_bounded_limit() -> None:
    from webarchiver.api.routes_generated_scripts import list_ai_call_usage_scorecard

    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-call-usage-scorecard-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.ai_call_usage_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_ai_call_usage_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_generated_crawler_deployment_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "dagster-inspired-generated-crawler-deployment-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_deployment_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_deployment_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_quality_improvement_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "whylogs-evidently-inspired-generated-quality-improvement-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.quality_improvement_profile",
        return_value=expected,
    ) as mock_profile:
        result = list_quality_improvement_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_browser_trace_readiness_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.browser_trace_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_browser_trace_readiness_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_usefulness_pressure_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.usefulness_pressure_profile",
        return_value=expected,
    ) as mock_profile:
        result = list_generated_crawler_usefulness_pressure_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_learning_backlog_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "evidently-guardrails-inspired-generated-learning-backlog-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_backlog_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_backlog_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_learning_export_readiness_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_export_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_export_readiness_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_monitoring_change_evidence_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "changedetection-urlwatch-inspired-generated-monitoring-change-evidence-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.monitoring_change_evidence_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_monitoring_change_evidence_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_learning_export_capacity_plan_route_delegates_inputs() -> None:
    expected = {"profile": "label-studio-mlflow-delta-inspired-generated-learning-export-capacity-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_export_capacity_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_learning_export_capacity_plan(
            expected_run_count=100_000_000,
            average_compact_row_bytes=768,
            learning_backlog_candidate_rate=0.08,
            validation_holdout_fraction=0.2,
            retained_export_window_count=6,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_run_count=100_000_000,
        average_compact_row_bytes=768,
        learning_backlog_candidate_rate=0.08,
        validation_holdout_fraction=0.2,
        retained_export_window_count=6,
        shard_count=2048,
    )


def test_generated_crawler_learning_snapshot_manifest_plan_route_delegates_inputs() -> None:
    expected = {"profile": "delta-openlineage-inspired-generated-learning-snapshot-manifest-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_snapshot_manifest_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_learning_snapshot_manifest_plan(
            expected_export_row_count=48_000_000,
            average_manifest_entry_bytes=256,
            export_window_count=6,
            shard_count=2048,
            checkpoint_interval_windows=2,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_export_row_count=48_000_000,
        average_manifest_entry_bytes=256,
        export_window_count=6,
        shard_count=2048,
        checkpoint_interval_windows=2,
    )


def test_generated_crawler_saved_field_coverage_plan_route_delegates_inputs() -> None:
    expected = {"profile": "singer-great-expectations-inspired-generated-saved-field-coverage-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.saved_field_coverage_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_saved_field_coverage_plan(
            expected_run_count=100_000_000,
            average_declared_field_count=12,
            observed_field_coverage_rate=0.65,
            average_field_evidence_row_bytes=96,
            retained_evidence_window_count=8,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_run_count=100_000_000,
        average_declared_field_count=12,
        observed_field_coverage_rate=0.65,
        average_field_evidence_row_bytes=96,
        retained_evidence_window_count=8,
        shard_count=2048,
    )


def test_generated_crawler_saved_field_coverage_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.saved_field_coverage_plan",
        side_effect=ValueError("observed_field_coverage_rate must be between 0 and 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_saved_field_coverage_plan(observed_field_coverage_rate=1.1)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "observed_field_coverage_rate must be between 0 and 1"
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_content_near_duplicate_index_plan_route_delegates_inputs() -> None:
    expected = {"profile": "datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.content_near_duplicate_index_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_content_near_duplicate_index_plan(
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

    assert result == expected
    mock_plan.assert_called_once_with(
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


def test_generated_crawler_content_near_duplicate_index_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.content_near_duplicate_index_plan",
        side_effect=ValueError("minhash_permutation_count must be divisible by lsh_band_count"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_content_near_duplicate_index_plan(
                minhash_permutation_count=127,
                lsh_band_count=32,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "minhash_permutation_count must be divisible by lsh_band_count"
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_saved_information_yield_plan_route_delegates_inputs() -> None:
    expected = {"profile": "extruct-trafilatura-inspired-generated-saved-information-yield-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.saved_information_yield_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_saved_information_yield_plan(
            expected_capture_count=100_000_000_000,
            baseline_extracted_bytes_per_capture=3_072,
            ai_extracted_bytes_per_capture=512,
            ai_script_coverage_rate=0.6,
            expected_script_count=10_000,
            per_script_template_signature_bytes=2_048,
            saved_record_index_row_bytes=96,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_capture_count=100_000_000_000,
        baseline_extracted_bytes_per_capture=3_072,
        ai_extracted_bytes_per_capture=512,
        ai_script_coverage_rate=0.6,
        expected_script_count=10_000,
        per_script_template_signature_bytes=2_048,
        saved_record_index_row_bytes=96,
        shard_count=1024,
    )


def test_generated_crawler_saved_information_yield_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.saved_information_yield_plan",
        side_effect=ValueError("ai_extracted_bytes_per_capture must be < baseline_extracted_bytes_per_capture"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_saved_information_yield_plan(
                ai_extracted_bytes_per_capture=5_000,
                baseline_extracted_bytes_per_capture=3_000,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail").startswith("ai_extracted_bytes_per_capture must be <")
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_extraction_schema_migration_plan_route_delegates_inputs() -> None:
    expected = {"profile": "airbyte-singer-inspired-generated-extraction-schema-migration-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.extraction_schema_migration_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_extraction_schema_migration_plan(
            expected_script_count=10_000,
            average_schema_versions_per_script=3,
            saved_records_per_script_version=1_000_000,
            baseline_re_extraction_bytes_per_record=1_024,
            schema_lineage_row_bytes=192,
            migrated_records_rate=0.6,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_script_count=10_000,
        average_schema_versions_per_script=3,
        saved_records_per_script_version=1_000_000,
        baseline_re_extraction_bytes_per_record=1_024,
        schema_lineage_row_bytes=192,
        migrated_records_rate=0.6,
        shard_count=1024,
    )


def test_generated_crawler_extraction_schema_migration_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.extraction_schema_migration_plan",
        side_effect=ValueError("migrated_records_rate must be >= 0 and <= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_extraction_schema_migration_plan(
                migrated_records_rate=1.5,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "migrated_records_rate must be >= 0 and <= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_accuracy_improvement_tracking_plan_route_delegates_inputs() -> None:
    expected = {
        "profile": "webarena-great-expectations-inspired-generated-accuracy-improvement-tracking-plan-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.accuracy_improvement_tracking_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_accuracy_improvement_tracking_plan(
            expected_script_count=10_000,
            expected_versions_per_year=4,
            project_horizon_years=5,
            benchmark_sample_size_per_version=100,
            accuracy_metric_count=5,
            accuracy_history_row_bytes=96,
            regression_alert_row_bytes=160,
            benchmark_fixture_bytes_per_url=16_384,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_script_count=10_000,
        expected_versions_per_year=4,
        project_horizon_years=5,
        benchmark_sample_size_per_version=100,
        accuracy_metric_count=5,
        accuracy_history_row_bytes=96,
        regression_alert_row_bytes=160,
        benchmark_fixture_bytes_per_url=16_384,
        shard_count=1024,
    )


def test_generated_crawler_accuracy_improvement_tracking_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.accuracy_improvement_tracking_plan",
        side_effect=ValueError("expected_versions_per_year must be >= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_accuracy_improvement_tracking_plan(
                expected_versions_per_year=0,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "expected_versions_per_year must be >= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_provenance_audit_ledger_plan_route_delegates_inputs() -> None:
    expected = {"profile": "openlineage-archivematica-inspired-generated-provenance-audit-ledger-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.provenance_audit_ledger_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_provenance_audit_ledger_plan(
            expected_script_count=10_000,
            expected_runs_per_script_per_year=12,
            project_horizon_years=5,
            provenance_row_bytes=256,
            prompt_artifact_row_bytes=128,
            model_version_registry_row_bytes=256,
            expected_distinct_prompt_artifacts_per_script=4,
            expected_distinct_model_versions=20,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_script_count=10_000,
        expected_runs_per_script_per_year=12,
        project_horizon_years=5,
        provenance_row_bytes=256,
        prompt_artifact_row_bytes=128,
        model_version_registry_row_bytes=256,
        expected_distinct_prompt_artifacts_per_script=4,
        expected_distinct_model_versions=20,
        shard_count=1024,
    )


def test_generated_crawler_provenance_audit_ledger_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.provenance_audit_ledger_plan",
        side_effect=ValueError("provenance_row_bytes must be >= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_provenance_audit_ledger_plan(
                provenance_row_bytes=0,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "provenance_row_bytes must be >= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_user_topic_intent_ledger_plan_route_delegates_inputs() -> None:
    expected = {"profile": "hyphe-label-studio-inspired-generated-user-topic-intent-ledger-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.user_topic_intent_ledger_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_user_topic_intent_ledger_plan(
            expected_user_topic_intent_count=1_000_000,
            expected_pivot_sites_per_intent=5,
            average_intent_row_bytes=256,
            average_topic_profile_row_bytes=512,
            average_intent_state_transition_row_bytes=96,
            expected_intent_state_transitions_per_intent=6,
            expected_active_intent_ratio=0.4,
            project_horizon_years=5,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_user_topic_intent_count=1_000_000,
        expected_pivot_sites_per_intent=5,
        average_intent_row_bytes=256,
        average_topic_profile_row_bytes=512,
        average_intent_state_transition_row_bytes=96,
        expected_intent_state_transitions_per_intent=6,
        expected_active_intent_ratio=0.4,
        project_horizon_years=5,
        shard_count=1024,
    )


def test_generated_crawler_user_topic_intent_ledger_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.user_topic_intent_ledger_plan",
        side_effect=ValueError("expected_active_intent_ratio must be >= 0 and <= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_user_topic_intent_ledger_plan(
                expected_active_intent_ratio=1.5,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "expected_active_intent_ratio must be >= 0 and <= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_spec_compilation_readiness_plan_route_delegates_inputs() -> None:
    expected = {"profile": "airbyte-stagehand-firecrawl-inspired-generated-spec-compilation-readiness-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.spec_compilation_readiness_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_spec_compilation_readiness_plan(
            expected_script_count=10_000,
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
            fallback_python_script_count_per_horizon=1_000,
            shard_count=1024,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_script_count=10_000,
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
        fallback_python_script_count_per_horizon=1_000,
        shard_count=1024,
    )


def test_generated_crawler_spec_compilation_readiness_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.spec_compilation_readiness_plan",
        side_effect=ValueError("expected_capabilities_per_spec must be >= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_spec_compilation_readiness_plan(
                expected_capabilities_per_spec=0,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "expected_capabilities_per_spec must be >= 1"
        else:
            raise AssertionError("expected HTTPException")


def test_generated_crawler_recurring_schedule_capacity_plan_route_delegates_inputs() -> None:
    expected = {"profile": "dagster-temporal-inspired-generated-recurring-schedule-capacity-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.recurring_schedule_capacity_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_recurring_schedule_capacity_plan(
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

    assert result == expected
    mock_plan.assert_called_once_with(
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


def test_generated_crawler_recurring_schedule_capacity_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.recurring_schedule_capacity_plan",
        side_effect=ValueError("expected_site_count must be >= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_recurring_schedule_capacity_plan(expected_site_count=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "expected_site_count must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_generated_crawler_monitoring_window_capacity_plan_route_delegates_inputs() -> None:
    expected = {"profile": "dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.monitoring_window_capacity_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_monitoring_window_capacity_plan(
            expected_site_count=100_000,
            topics_per_site=5,
            monitoring_window_hours=6,
            average_interval_hours=24,
            average_urls_per_run=50,
            average_monitoring_row_bytes=192,
            worker_count=2_000,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_site_count=100_000,
        topics_per_site=5,
        monitoring_window_hours=6,
        average_interval_hours=24,
        average_urls_per_run=50,
        average_monitoring_row_bytes=192,
        worker_count=2_000,
        shard_count=2048,
    )


def test_generated_crawler_monitoring_window_capacity_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.monitoring_window_capacity_plan",
        side_effect=ValueError("monitoring_window_hours must be >= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_monitoring_window_capacity_plan(monitoring_window_hours=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "monitoring_window_hours must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_generated_crawler_monitoring_change_evidence_plan_route_delegates_inputs() -> None:
    expected = {"profile": "evidently-whylogs-inspired-generated-monitoring-change-evidence-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.monitoring_change_evidence_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_monitoring_change_evidence_plan(
            expected_site_count=100_000,
            topics_per_site=5,
            retained_monitoring_window_count=30,
            average_runs_per_monitoring_window=1,
            drift_candidate_rate=0.12,
            average_change_evidence_row_bytes=224,
            shard_count=2048,
        )

    assert result == expected
    mock_plan.assert_called_once_with(
        expected_site_count=100_000,
        topics_per_site=5,
        retained_monitoring_window_count=30,
        average_runs_per_monitoring_window=1,
        drift_candidate_rate=0.12,
        average_change_evidence_row_bytes=224,
        shard_count=2048,
    )


def test_generated_crawler_monitoring_change_evidence_plan_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.monitoring_change_evidence_plan",
        side_effect=ValueError("drift_candidate_rate must be > 0 and <= 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_monitoring_change_evidence_plan(drift_candidate_rate=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "drift_candidate_rate must be > 0 and <= 1"
            return
    raise AssertionError("expected HTTPException")


def test_generated_crawler_automation_plan_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "dagster-inspired-generated-crawler-automation-plan-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_plan",
        return_value=expected,
    ) as mock_plan:
        result = routes_generated_scripts.list_generated_crawler_automation_plan(limit=25, db=db)

    assert result == expected
    mock_plan.assert_called_once_with(db, limit=25)


def test_generated_crawler_recurring_schedule_readiness_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {
        "profile": "dagster-kubernetes-cronjob-inspired-generated-recurring-schedule-readiness-profile-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.recurring_schedule_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_recurring_schedule_readiness_profile(
            limit=25,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_automation_requests_route_records_bounded_plan() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-inspired-generated-crawler-automation-request-ledger-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_generated_crawler_automation_requests",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_crawler_automation_requests(limit=25, db=db)

    assert result == expected
    mock_record.assert_called_once_with(db, limit=25)


def test_generated_crawler_automation_requests_route_lists_bounded_status_filter() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-inspired-generated-crawler-automation-request-list-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.list_generated_crawler_automation_requests",
        return_value=expected,
    ) as mock_list:
        result = routes_generated_scripts.list_generated_crawler_automation_requests(
            limit=25,
            status="pending",
            db=db,
        )

    assert result == expected
    mock_list.assert_called_once_with(db, limit=25, status="pending", automation_kind=None)


def test_generated_crawler_automation_requests_route_lists_automation_kind_filter() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-inspired-generated-crawler-automation-request-list-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.list_generated_crawler_automation_requests",
        return_value=expected,
    ) as mock_list:
        result = routes_generated_scripts.list_generated_crawler_automation_requests(
            limit=25,
            status="pending",
            automation_kind="repair",
            db=db,
        )

    assert result == expected
    mock_list.assert_called_once_with(db, limit=25, status="pending", automation_kind="repair")


def test_generated_crawler_automation_requests_route_rejects_invalid_automation_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.list_generated_crawler_automation_requests",
    ) as mock_list:
        try:
            routes_generated_scripts.list_generated_crawler_automation_requests(
                limit=25,
                status="pending",
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_list.assert_not_called()


def test_generated_crawler_automation_request_queue_profile_route_delegates_limit_and_kind() -> None:
    db = MagicMock()
    expected = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-queue-profile-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_queue_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_automation_request_queue_profile(
            limit=25,
            automation_kind="repair",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, automation_kind="repair")


def test_generated_crawler_automation_request_queue_profile_route_rejects_invalid_automation_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_queue_profile",
    ) as mock_profile:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_queue_profile(
                limit=25,
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_profile.assert_not_called()


def test_generated_crawler_automation_request_completion_outcome_profile_route_delegates_limit_and_kind() -> None:
    db = MagicMock()
    expected = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-outcome-profile-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_completion_outcome_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_automation_request_completion_outcome_profile(
            limit=25,
            automation_kind="repair",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, automation_kind="repair")


def test_generated_crawler_automation_request_completion_outcome_profile_route_rejects_invalid_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_completion_outcome_profile",
    ) as mock_profile:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_completion_outcome_profile(
                limit=25,
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_profile.assert_not_called()


def test_generated_crawler_automation_request_improvement_priority_profile_route_delegates_limit_and_kind() -> None:
    db = MagicMock()
    expected = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-improvement-priority-profile-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_improvement_priority_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_automation_request_improvement_priority_profile(
            limit=25,
            automation_kind="repair",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, automation_kind="repair")


def test_generated_crawler_automation_request_improvement_priority_profile_route_rejects_invalid_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_improvement_priority_profile",
    ) as mock_profile:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_improvement_priority_profile(
                limit=25,
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_profile.assert_not_called()


def test_generated_crawler_automation_request_repair_advisory_preview_route_delegates_limit_and_kind() -> None:
    db = MagicMock()
    expected = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-repair-advisory-preview-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_repair_advisory_preview",
        return_value=expected,
    ) as mock_preview:
        result = routes_generated_scripts.list_generated_crawler_automation_request_repair_advisory_preview(
            limit=25,
            automation_kind="repair",
            repair_action="prioritize_generated_spec_or_schema_repair",
            failure_reason="schema_validation_failed",
            db=db,
        )

    assert result == expected
    mock_preview.assert_called_once_with(
        db,
        limit=25,
        automation_kind="repair",
        repair_action="prioritize_generated_spec_or_schema_repair",
        failure_reason="schema_validation_failed",
    )


def test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_invalid_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_repair_advisory_preview",
    ) as mock_preview:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_repair_advisory_preview(
                limit=25,
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_preview.assert_not_called()


def test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_invalid_repair_action_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_repair_advisory_preview",
    ) as mock_preview:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_repair_advisory_preview(
                limit=25,
                repair_action="run_crawler_now",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == (
                "repair_action must be manual_review_before_requeue, "
                "prioritize_generated_spec_or_schema_repair, inspect_worker_runtime, "
                "or inspect_failed_request_summary"
            )
        else:
            raise AssertionError("expected 400")

    mock_preview.assert_not_called()


def test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_raw_failure_reason_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_repair_advisory_preview",
    ) as mock_preview:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_repair_advisory_preview(
                limit=25,
                failure_reason="https://private.example/failure",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "failure_reason must be a compact low-cardinality token"
        else:
            raise AssertionError("expected 400")

    mock_preview.assert_not_called()


def test_generated_crawler_automation_request_retry_backoff_profile_route_delegates_policy() -> None:
    db = MagicMock()
    expected = {
        "profile": "airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_retry_backoff_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_automation_request_retry_backoff_profile(
            limit=25,
            automation_kind="repair",
            max_retry_count=5,
            initial_backoff_seconds=60,
            max_backoff_seconds=900,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        automation_kind="repair",
        max_retry_count=5,
        initial_backoff_seconds=60,
        max_backoff_seconds=900,
    )


def test_generated_crawler_automation_request_retry_backoff_profile_route_rejects_invalid_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_retry_backoff_profile",
    ) as mock_profile:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_retry_backoff_profile(
                limit=25,
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_profile.assert_not_called()


def test_generated_crawler_automation_request_retry_backoff_profile_route_maps_invalid_policy_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "generated_crawler_automation_request_retry_backoff_profile",
        side_effect=ValueError("max_backoff_seconds must be >= initial_backoff_seconds"),
    ) as mock_profile:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_retry_backoff_profile(
                limit=25,
                initial_backoff_seconds=600,
                max_backoff_seconds=300,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_backoff_seconds must be >= initial_backoff_seconds"
        else:
            raise AssertionError("expected 400")

    mock_profile.assert_called_once_with(
        db,
        limit=25,
        automation_kind=None,
        max_retry_count=3,
        initial_backoff_seconds=600,
        max_backoff_seconds=300,
    )


def test_generated_crawler_automation_request_health_profile_route_delegates_bounded_limit_and_max_stalled() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_health_profile",
        return_value=expected,
    ) as mock_health:
        result = routes_generated_scripts.list_generated_crawler_automation_request_health_profile(
            limit=25,
            max_stalled_count=5,
            db=db,
        )

    assert result == expected
    mock_health.assert_called_once_with(db, limit=25, max_stalled_count=5, automation_kind=None)


def test_generated_crawler_automation_request_health_profile_route_delegates_automation_kind_filter() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_health_profile",
        return_value=expected,
    ) as mock_health:
        result = routes_generated_scripts.list_generated_crawler_automation_request_health_profile(
            limit=25,
            max_stalled_count=5,
            automation_kind="repair",
            db=db,
        )

    assert result == expected
    mock_health.assert_called_once_with(db, limit=25, max_stalled_count=5, automation_kind="repair")


def test_generated_crawler_automation_request_health_profile_route_rejects_invalid_automation_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_health_profile",
    ) as mock_health:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_health_profile(
                limit=25,
                max_stalled_count=5,
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_health.assert_not_called()


def test_generated_crawler_automation_request_dead_letter_review_route_delegates_bounded_limit() -> None:
    db = MagicMock()
    expected = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_dead_letter_review",
        return_value=expected,
    ) as mock_review:
        result = routes_generated_scripts.list_generated_crawler_automation_request_dead_letter_review(
            limit=25,
            db=db,
        )

    assert result == expected
    mock_review.assert_called_once_with(db, limit=25, automation_kind=None)


def test_generated_crawler_automation_request_dead_letter_review_route_delegates_automation_kind_filter() -> None:
    db = MagicMock()
    expected = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_dead_letter_review",
        return_value=expected,
    ) as mock_review:
        result = routes_generated_scripts.list_generated_crawler_automation_request_dead_letter_review(
            limit=25,
            automation_kind="repair",
            db=db,
        )

    assert result == expected
    mock_review.assert_called_once_with(db, limit=25, automation_kind="repair")


def test_generated_crawler_automation_request_dead_letter_review_route_rejects_invalid_automation_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_crawler_automation_request_dead_letter_review",
    ) as mock_review:
        try:
            routes_generated_scripts.list_generated_crawler_automation_request_dead_letter_review(
                limit=25,
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_review.assert_not_called()


def test_requeue_failed_generated_crawler_automation_request_route_delegates_with_reviewer() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.requeue_failed_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_requeue:
        result = routes_generated_scripts.requeue_failed_generated_crawler_automation_request(
            735,
            {"reviewer": "alice"},
            db=db,
        )

    assert result == expected
    mock_requeue.assert_called_once_with(db, request_id=735, reviewer="alice")


def test_requeue_failed_generated_crawler_automation_request_route_rejects_blank_reviewer_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.requeue_failed_generated_crawler_automation_request",
    ) as mock_requeue:
        try:
            routes_generated_scripts.requeue_failed_generated_crawler_automation_request(
                735,
                {"reviewer": " "},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "reviewer is required"
        else:
            raise AssertionError("expected 400")

    mock_requeue.assert_not_called()


def test_retry_requeue_failed_generated_crawler_automation_request_route_delegates_policy() -> None:
    db = MagicMock()
    expected = {
        "profile": "celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "retry_requeue_failed_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_retry_requeue:
        result = routes_generated_scripts.retry_requeue_failed_generated_crawler_automation_request(
            781,
            {
                "reviewer": "bob",
                "max_retry_count": 5,
                "initial_backoff_seconds": 60,
                "max_backoff_seconds": 900,
            },
            db=db,
        )

    assert result == expected
    mock_retry_requeue.assert_called_once_with(
        db,
        request_id=781,
        reviewer="bob",
        max_retry_count=5,
        initial_backoff_seconds=60,
        max_backoff_seconds=900,
    )


def test_retry_requeue_failed_generated_crawler_automation_request_route_rejects_blank_reviewer_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "retry_requeue_failed_generated_crawler_automation_request",
    ) as mock_retry_requeue:
        try:
            routes_generated_scripts.retry_requeue_failed_generated_crawler_automation_request(
                781,
                {"reviewer": " "},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "reviewer is required"
        else:
            raise AssertionError("expected 400")

    mock_retry_requeue.assert_not_called()


def test_retry_requeue_failed_generated_crawler_automation_request_route_maps_invalid_policy_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "retry_requeue_failed_generated_crawler_automation_request",
        side_effect=ValueError("max_backoff_seconds must be >= initial_backoff_seconds"),
    ) as mock_retry_requeue:
        try:
            routes_generated_scripts.retry_requeue_failed_generated_crawler_automation_request(
                781,
                {
                    "reviewer": "bob",
                    "initial_backoff_seconds": 600,
                    "max_backoff_seconds": 300,
                },
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_backoff_seconds must be >= initial_backoff_seconds"
        else:
            raise AssertionError("expected 400")

    mock_retry_requeue.assert_called_once_with(
        db,
        request_id=781,
        reviewer="bob",
        max_retry_count=3,
        initial_backoff_seconds=600,
        max_backoff_seconds=300,
    )


def test_retry_requeue_ready_generated_crawler_automation_requests_route_delegates_policy() -> None:
    db = MagicMock()
    expected = {
        "profile": "rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "retry_requeue_ready_generated_crawler_automation_requests",
        return_value=expected,
    ) as mock_retry_ready:
        result = routes_generated_scripts.retry_requeue_ready_generated_crawler_automation_requests(
            {
                "reviewer": "dana",
                "limit": 25,
                "automation_kind": "repair",
                "max_retry_count": 5,
                "initial_backoff_seconds": 60,
                "max_backoff_seconds": 900,
            },
            db=db,
        )

    assert result == expected
    mock_retry_ready.assert_called_once_with(
        db,
        reviewer="dana",
        limit=25,
        automation_kind="repair",
        max_retry_count=5,
        initial_backoff_seconds=60,
        max_backoff_seconds=900,
    )


def test_retry_requeue_ready_generated_crawler_automation_requests_route_rejects_invalid_input_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "retry_requeue_ready_generated_crawler_automation_requests",
    ) as mock_retry_ready:
        for payload, detail in (
            ({"reviewer": " "}, "reviewer is required"),
            ({"reviewer": "dana", "limit": 0}, "limit must be between 1 and 100"),
            ({"reviewer": "dana", "limit": "20"}, "limit must be an integer"),
            (
                {"reviewer": "dana", "automation_kind": "unknown"},
                "automation_kind must be schedule, sensor, or repair",
            ),
        ):
            try:
                routes_generated_scripts.retry_requeue_ready_generated_crawler_automation_requests(payload, db=db)
            except Exception as exc:
                assert getattr(exc, "status_code") == 400
                assert getattr(exc, "detail") == detail
            else:
                raise AssertionError("expected 400")

    mock_retry_ready.assert_not_called()


def test_retry_requeue_ready_generated_crawler_automation_requests_route_maps_invalid_policy_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "retry_requeue_ready_generated_crawler_automation_requests",
        side_effect=ValueError("max_backoff_seconds must be >= initial_backoff_seconds"),
    ) as mock_retry_ready:
        try:
            routes_generated_scripts.retry_requeue_ready_generated_crawler_automation_requests(
                {
                    "reviewer": "dana",
                    "initial_backoff_seconds": 600,
                    "max_backoff_seconds": 300,
                },
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_backoff_seconds must be >= initial_backoff_seconds"
        else:
            raise AssertionError("expected 400")

    mock_retry_ready.assert_called_once_with(
        db,
        reviewer="dana",
        limit=20,
        automation_kind=None,
        max_retry_count=3,
        initial_backoff_seconds=600,
        max_backoff_seconds=300,
    )


def test_requeue_dead_letter_generated_crawler_automation_requests_route_delegates_reviewer_limit_and_kind() -> None:
    db = MagicMock()
    expected = {
        "profile": "rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "requeue_dead_letter_generated_crawler_automation_requests",
        return_value=expected,
    ) as mock_requeue:
        result = routes_generated_scripts.requeue_dead_letter_generated_crawler_automation_requests(
            {"reviewer": "erin", "limit": 5, "automation_kind": "repair"},
            db=db,
        )

    assert result == expected
    mock_requeue.assert_called_once_with(db, reviewer="erin", limit=5, automation_kind="repair")


def test_requeue_dead_letter_generated_crawler_automation_requests_route_rejects_invalid_input() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "requeue_dead_letter_generated_crawler_automation_requests",
    ) as mock_requeue:
        for payload, detail in (
            ({"reviewer": " "}, "reviewer is required"),
            ({"reviewer": "erin", "automation_kind": "crawler"}, "automation_kind must be schedule, sensor, or repair"),
        ):
            try:
                routes_generated_scripts.requeue_dead_letter_generated_crawler_automation_requests(payload, db=db)
            except Exception as exc:
                assert getattr(exc, "status_code") == 400
                assert getattr(exc, "detail") == detail
            else:
                raise AssertionError("expected 400")

    mock_requeue.assert_not_called()


def test_requeue_dead_letter_generated_crawler_automation_requests_route_maps_service_value_error() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "requeue_dead_letter_generated_crawler_automation_requests",
        side_effect=ValueError("dead letter scan failed"),
    ) as mock_requeue:
        try:
            routes_generated_scripts.requeue_dead_letter_generated_crawler_automation_requests(
                {"reviewer": "erin", "limit": 1},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "dead letter scan failed"
        else:
            raise AssertionError("expected 400")

    mock_requeue.assert_called_once_with(db, reviewer="erin", limit=1, automation_kind=None)


def test_generated_crawler_automation_request_claim_next_route_delegates_with_worker_and_visibility_timeout() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_claim_next:
        result = routes_generated_scripts.claim_next_generated_crawler_automation_request(
            {"worker_id": "worker-a", "visibility_timeout_seconds": 45},
            db=db,
        )

    assert result == expected
    mock_claim_next.assert_called_once_with(
        db,
        worker_id="worker-a",
        automation_kind=None,
        visibility_timeout_seconds=45,
    )


def test_generated_crawler_automation_request_claim_next_preview_route_delegates_automation_kind_filter() -> None:
    db = MagicMock()
    expected = {
        "profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-preview-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.preview_next_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_preview:
        result = routes_generated_scripts.preview_next_generated_crawler_automation_request(
            automation_kind="repair",
            db=db,
        )

    assert result == expected
    mock_preview.assert_called_once_with(db, automation_kind="repair")


def test_generated_crawler_automation_request_claim_next_preview_route_rejects_invalid_automation_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.preview_next_generated_crawler_automation_request",
    ) as mock_preview:
        try:
            routes_generated_scripts.preview_next_generated_crawler_automation_request(
                automation_kind="unknown",
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_preview.assert_not_called()


def test_generated_crawler_automation_request_claim_next_route_delegates_automation_kind_filter() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_claim_next:
        result = routes_generated_scripts.claim_next_generated_crawler_automation_request(
            {"worker_id": "repair-worker", "automation_kind": "repair", "visibility_timeout_seconds": 45},
            db=db,
        )

    assert result == expected
    mock_claim_next.assert_called_once_with(
        db,
        worker_id="repair-worker",
        automation_kind="repair",
        visibility_timeout_seconds=45,
    )


def test_generated_crawler_automation_request_claim_next_route_rejects_invalid_automation_kind_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_generated_crawler_automation_request",
    ) as mock_claim_next:
        try:
            routes_generated_scripts.claim_next_generated_crawler_automation_request(
                {"worker_id": "worker-a", "automation_kind": "unknown", "visibility_timeout_seconds": 45},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "automation_kind must be schedule, sensor, or repair"
        else:
            raise AssertionError("expected 400")

    mock_claim_next.assert_not_called()


def test_generated_crawler_automation_request_claim_next_route_rejects_blank_worker_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_generated_crawler_automation_request",
    ) as mock_claim_next:
        try:
            routes_generated_scripts.claim_next_generated_crawler_automation_request(
                {"worker_id": " ", "visibility_timeout_seconds": 45},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "worker_id is required"
        else:
            raise AssertionError("expected 400")

    mock_claim_next.assert_not_called()


def test_generated_crawler_automation_request_claim_route_delegates_with_worker_and_visibility_timeout() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-inspired-generated-crawler-automation-request-claim-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_claim:
        result = routes_generated_scripts.claim_generated_crawler_automation_request(
            701,
            {"worker_id": "worker-a", "visibility_timeout_seconds": 45},
            db=db,
        )

    assert result == expected
    mock_claim.assert_called_once_with(
        db,
        request_id=701,
        worker_id="worker-a",
        visibility_timeout_seconds=45,
    )


def test_generated_crawler_automation_request_claim_route_rejects_invalid_payload_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_generated_crawler_automation_request",
    ) as mock_claim:
        try:
            routes_generated_scripts.claim_generated_crawler_automation_request(
                701,
                {"worker_id": " ", "visibility_timeout_seconds": 45},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "worker_id is required"
        else:
            raise AssertionError("expected 400")

    mock_claim.assert_not_called()


def test_generated_crawler_automation_request_stale_reclaim_route_delegates_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.reclaim_stale_generated_crawler_automation_requests",
        return_value=expected,
    ) as mock_reclaim:
        result = routes_generated_scripts.reclaim_stale_generated_crawler_automation_requests(limit=25, db=db)

    assert result == expected
    mock_reclaim.assert_called_once_with(db, limit=25, max_stalled_count=3)


def test_generated_crawler_automation_request_stale_reclaim_route_delegates_max_stalled_count() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.reclaim_stale_generated_crawler_automation_requests",
        return_value=expected,
    ) as mock_reclaim:
        result = routes_generated_scripts.reclaim_stale_generated_crawler_automation_requests(
            limit=25,
            max_stalled_count=5,
            db=db,
        )

    assert result == expected
    mock_reclaim.assert_called_once_with(db, limit=25, max_stalled_count=5)


def test_generated_crawler_automation_request_stale_reclaim_route_rejects_invalid_max_stalled_count() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.reclaim_stale_generated_crawler_automation_requests",
    ) as mock_reclaim:
        try:
            routes_generated_scripts.reclaim_stale_generated_crawler_automation_requests(
                limit=25,
                max_stalled_count=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_stalled_count must be between 1 and 100"
        else:
            raise AssertionError("expected 400")

    mock_reclaim.assert_not_called()


def test_generated_crawler_automation_request_heartbeat_route_delegates_with_token_stage_and_progress() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.heartbeat_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_heartbeat:
        result = routes_generated_scripts.heartbeat_generated_crawler_automation_request(
            731,
            {
                "worker_id": "worker-a",
                "claim_token": "claim-token",
                "worker_stage": "saving",
                "progress_summary": {"saved_record_count": 2},
            },
            db=db,
        )

    assert result == expected
    mock_heartbeat.assert_called_once_with(
        db,
        request_id=731,
        worker_id="worker-a",
        claim_token="claim-token",
        worker_stage="saving",
        progress_summary={"saved_record_count": 2},
    )


def test_generated_crawler_automation_request_heartbeat_route_rejects_blank_stage_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.heartbeat_generated_crawler_automation_request",
    ) as mock_heartbeat:
        try:
            routes_generated_scripts.heartbeat_generated_crawler_automation_request(
                731,
                {"worker_id": "worker-a", "claim_token": "claim-token", "worker_stage": " "},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "worker_stage is required"
        else:
            raise AssertionError("expected 400")

    mock_heartbeat.assert_not_called()


def test_generated_crawler_automation_request_renewal_route_delegates_with_token_and_timeout() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.renew_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_renew:
        result = routes_generated_scripts.renew_generated_crawler_automation_request(
            705,
            {"worker_id": "worker-a", "claim_token": "claim-token", "visibility_timeout_seconds": 120},
            db=db,
        )

    assert result == expected
    mock_renew.assert_called_once_with(
        db,
        request_id=705,
        worker_id="worker-a",
        claim_token="claim-token",
        visibility_timeout_seconds=120,
    )


def test_generated_crawler_automation_request_renewal_route_rejects_invalid_payload_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.renew_generated_crawler_automation_request",
    ) as mock_renew:
        try:
            routes_generated_scripts.renew_generated_crawler_automation_request(
                705,
                {"worker_id": "worker-a", "claim_token": "claim-token", "visibility_timeout_seconds": 0},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "visibility_timeout_seconds must be between 1 and 3600"
        else:
            raise AssertionError("expected 400")

    mock_renew.assert_not_called()


def test_generated_crawler_automation_request_completion_route_delegates_with_token_and_status() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.complete_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_complete:
        result = routes_generated_scripts.complete_generated_crawler_automation_request(
            703,
            {
                "worker_id": "worker-a",
                "claim_token": "claim-token",
                "completion_status": "completed",
                "completion_summary": {"saved_record_count": 0},
            },
            db=db,
        )

    assert result == expected
    mock_complete.assert_called_once_with(
        db,
        request_id=703,
        worker_id="worker-a",
        claim_token="claim-token",
        completion_status="completed",
        completion_summary={"saved_record_count": 0},
    )


def test_generated_crawler_automation_request_completion_route_rejects_invalid_payload_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.complete_generated_crawler_automation_request",
    ) as mock_complete:
        try:
            routes_generated_scripts.complete_generated_crawler_automation_request(
                703,
                {"worker_id": "worker-a", "claim_token": "claim-token", "completion_status": "running"},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "completion_status must be completed or failed"
        else:
            raise AssertionError("expected 400")

    mock_complete.assert_not_called()


def test_generated_crawler_automation_request_completion_route_rejects_oversized_summary_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.complete_generated_crawler_automation_request",
    ) as mock_complete:
        try:
            routes_generated_scripts.complete_generated_crawler_automation_request(
                703,
                {
                    "worker_id": "worker-a",
                    "claim_token": "claim-token",
                    "completion_status": "completed",
                    "completion_summary": {f"field_{index}": index for index in range(21)},
                },
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "completion_summary must contain 20 fields or fewer"
        else:
            raise AssertionError("expected 400")

    mock_complete.assert_not_called()


def test_create_generated_script_passes_max_evaluation_repair_cycles() -> None:
    db = MagicMock()
    expected = {"script_id": 3, "evaluation_repair_cycles_used": 1}

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        return_value=expected,
    ) as mock_create:
        result = create_generated_script(
            {
                "samples": [{"url": "https://example.com"}],
                "use_generated_spec": True,
                "max_evaluation_repair_cycles": 1,
            },
            db,
        )

    assert result == expected
    mock_create.assert_called_once_with(
        db,
        samples=[{"url": "https://example.com"}],
        suggested_script_name=None,
        apex_domain=None,
        trial_urls=None,
        benchmark_dataset_id=None,
        summarize_samples=False,
        use_generated_spec=True,
        max_evaluation_repair_cycles=1,
    )


def test_create_generated_script_rejects_non_integer_max_evaluation_repair_cycles() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial") as mock_create:
        try:
            create_generated_script(
                {
                    "samples": [{"url": "https://example.com"}],
                    "use_generated_spec": True,
                    "max_evaluation_repair_cycles": "1",
                },
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_evaluation_repair_cycles must be a non-negative integer"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_generated_script_maps_llm_output_errors_to_structured_502() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        side_effect=LLMProviderOutputError("model response missing required field: script_name"),
    ):
        try:
            create_generated_script({"samples": [{"url": "https://example.com"}]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 502
            assert getattr(exc, "detail") == {
                "error": "ai_provider_invalid_output",
                "message": "model response missing required field: script_name",
            }
        else:
            raise AssertionError("expected 502")


def test_create_generated_script_includes_llm_output_feedback_in_502_detail() -> None:
    db = MagicMock()
    feedback = {
        "status": "invalid",
        "errors": [{"path": "save_policy", "message": "missing useful information", "type": "value_error"}],
        "repair_instructions": ["Add save_policy.useful_information with the target facts to preserve."],
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        side_effect=LLMProviderOutputError("generated_spec is invalid", feedback=feedback),
    ):
        try:
            create_generated_script({"samples": [{"url": "https://example.com"}]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 502
            assert getattr(exc, "detail") == {
                "error": "ai_provider_invalid_output",
                "message": "generated_spec is invalid",
                "feedback": feedback,
            }
        else:
            raise AssertionError("expected 502")


def test_create_generated_script_maps_ai_config_errors_to_structured_503() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        side_effect=CodexAIConfigError("API key is required"),
    ):
        try:
            create_generated_script({"samples": [{"url": "https://example.com"}]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 503
            assert getattr(exc, "detail") == {
                "error": "ai_provider_not_configured",
                "message": "API key is required",
            }
        else:
            raise AssertionError("expected 503")


def test_create_generated_script_maps_provider_request_errors_to_structured_502() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        side_effect=LLMProviderError("model request failed: RuntimeError"),
    ):
        try:
            create_generated_script({"samples": [{"url": "https://example.com"}]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 502
            assert getattr(exc, "detail") == {
                "error": "ai_provider_request_failed",
                "message": "model request failed: RuntimeError",
            }
        else:
            raise AssertionError("expected 502")


def test_create_generated_script_maps_workflow_value_errors_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        side_effect=ValueError("samples must include at least one sample"),
    ):
        try:
            create_generated_script({"samples": [{"url": "https://example.com"}]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "samples must include at least one sample"
        else:
            raise AssertionError("expected 400")


def test_create_generated_script_rejects_non_boolean_summarize_samples() -> None:
    db = MagicMock()

    try:
        create_generated_script({"samples": [{"url": "https://example.com"}], "summarize_samples": "yes"}, db)
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "summarize_samples must be a boolean"
    else:
        raise AssertionError("expected 400")


def test_create_generated_script_rejects_non_boolean_use_generated_spec() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial") as mock_create:
        try:
            create_generated_script({"samples": [{"url": "https://example.com"}], "use_generated_spec": "yes"}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "use_generated_spec must be a boolean"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_generated_script_rejects_blank_trial_urls_before_workflow() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial") as mock_create:
        try:
            create_generated_script(
                {
                    "samples": [{"url": "https://example.com"}],
                    "trial_urls": ["https://example.com/ok", "  "],
                },
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "trial_urls must include non-empty URL values"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_generated_script_rejects_non_string_trial_urls_before_workflow() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial") as mock_create:
        try:
            create_generated_script(
                {
                    "samples": [{"url": "https://example.com"}],
                    "trial_urls": ["https://example.com/ok", 7],
                },
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "trial_urls must contain strings"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_benchmark_dataset_persists_reusable_trial_urls() -> None:
    db = MagicMock()
    expected = {"id": 9, "name": "example articles", "urls": []}

    with patch(
        "webarchiver.api.routes_generated_scripts.benchmark_dataset_service.create_dataset",
        return_value=expected,
    ) as mock_create:
        result = create_benchmark_dataset(
            {
                "name": "example articles",
                "apex_domain": "Example.com",
                "urls": ["https://example.com/article/1"],
            },
            db,
        )

    assert result == expected
    mock_create.assert_called_once_with(
        db,
        name="example articles",
        urls=["https://example.com/article/1"],
        apex_domain="example.com",
        description=None,
        source="manual",
        metadata=None,
    )


def test_create_benchmark_dataset_rejects_empty_url_list() -> None:
    db = MagicMock()

    try:
        create_benchmark_dataset({"name": "empty", "urls": []}, db)
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "urls must include at least one non-empty URL"
    else:
        raise AssertionError("expected 400")


def test_create_benchmark_dataset_rejects_blank_url_values() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.benchmark_dataset_service.create_dataset") as mock_create:
        try:
            create_benchmark_dataset({"name": "blank", "urls": ["  ", {"url": ""}]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "urls must include at least one non-empty URL"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_benchmark_dataset_rejects_non_string_object_url_values() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.benchmark_dataset_service.create_dataset") as mock_create:
        try:
            create_benchmark_dataset({"name": "bad", "urls": [{"url": 9}]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "urls must contain string url values"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_benchmark_dataset_rejects_non_string_scalar_url_values() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.benchmark_dataset_service.create_dataset") as mock_create:
        try:
            create_benchmark_dataset({"name": "bad", "urls": [9]}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "urls must contain strings or objects with string url"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_not_called()


def test_create_generated_script_returns_staged_workflow_payload() -> None:
    db = MagicMock()
    staged = {
        "profile": {"stage": "profile"},
        "generation": {"stage": "generate"},
        "evaluation": {"stage": "evaluate", "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"}},
        "registration": {"script_id": 5, "status": "draft", "router_registered": False, "router_target": None},
        "provider": "claude",
        "pipeline_stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "lineage": {"model": "gpt-5.5"},
        "run_id": 19,
    }

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial", return_value=staged):
        result = create_generated_script({"samples": [{"url": "https://example.com"}]}, db)

    assert result == staged


def test_create_generated_script_rejects_empty_samples() -> None:
    db = MagicMock()

    try:
        create_generated_script({"samples": []}, db)
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "samples must include at least one sample"
    else:
        raise AssertionError("expected 400")


def test_create_generated_script_rejects_non_object_samples() -> None:
    db = MagicMock()

    try:
        create_generated_script({"samples": ["https://example.com"]}, db)
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "samples must contain objects"
    else:
        raise AssertionError("expected 400")


def test_create_generated_script_rejects_samples_without_urls() -> None:
    db = MagicMock()

    try:
        create_generated_script({"samples": [{"title": "Missing URL"}, {"url": "  "}]}, db)
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "samples must include non-empty url values"
    else:
        raise AssertionError("expected 400")


def test_create_generated_script_rejects_non_string_sample_urls() -> None:
    db = MagicMock()

    try:
        create_generated_script({"samples": [{"url": 7}]}, db)
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "samples must include string url values"
    else:
        raise AssertionError("expected 400")


def test_list_generated_scripts_uses_configured_generated_dir(tmp_path) -> None:
    configured_dir = tmp_path / "generated"
    configured_dir.mkdir()
    (configured_dir / "alpha.py").write_text("# alpha", encoding="utf-8")
    (configured_dir / "beta.py").write_text("# beta", encoding="utf-8")
    (configured_dir / "notes.txt").write_text("ignore", encoding="utf-8")

    settings = type("Settings", (), {"generated_scripts_dir": str(configured_dir)})()

    with patch("webarchiver.application.script_generation.get_settings", return_value=settings):
        result = list_generated_scripts()

    assert result == {"files": ["alpha.py", "beta.py"]}


def test_get_generated_script_run_returns_persisted_evidence() -> None:
    db = MagicMock()
    expected = {
        "id": 19,
        "script_id": 5,
        "provider": "claude",
        "pipeline_stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "lineage": {"model": "gpt-5.5"},
    }

    with patch("webarchiver.api.routes_generated_scripts.run_service.get_generated_script_run", return_value=expected):
        result = get_generated_script_run(19, db)

    assert result == expected


def test_list_generated_script_runs_returns_recent_audit_summaries() -> None:
    db = MagicMock()
    expected = {
        "runs": [
            {
                "id": 19,
                "script_id": 5,
                "provider": "claude",
                "pipeline_stage": "evaluate",
                "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
            }
        ]
    }
    list_runs = getattr(routes_generated_scripts, "list_generated_script_runs", None)
    assert callable(list_runs)

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.list_generated_script_runs",
        return_value=expected,
    ) as mock_list:
        result = list_runs(db=db)

    assert result == expected
    mock_list.assert_called_once_with(db, limit=20)


def test_list_validation_outcome_scorecard_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "whylogs-inspired-generated-validation-profile-v1", "input_run_count": 3}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.validation_outcome_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_validation_outcome_scorecard(limit=20, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=20)


def test_list_saved_information_scorecard_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "unstructured-inspired-generated-saved-information-profile-v1", "input_run_count": 3}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.saved_information_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_saved_information_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_generated_crawler_content_near_duplicate_signature_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {
        "profile": "datasketch-inspired-generated-content-near-duplicate-signature-profile-v1",
        "input_run_count": 3,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.content_near_duplicate_signature_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_content_near_duplicate_signature_profile(
            limit=25,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_content_near_duplicate_index_feed_readiness_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {
        "profile": "datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1",
        "input_run_count": 3,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.content_near_duplicate_index_feed_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_content_near_duplicate_index_feed_readiness_profile(
            limit=25,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_list_structured_metadata_scorecard_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "extruct-inspired-generated-structured-metadata-profile-v1", "input_run_count": 3}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.structured_metadata_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_structured_metadata_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_list_selector_drift_scorecard_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "scrapling-inspired-generated-selector-drift-scorecard-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.selector_drift_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_selector_drift_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_list_selector_robustness_scorecard_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "robula-scrapling-inspired-generated-selector-robustness-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.selector_robustness_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_selector_robustness_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_list_browser_escalation_scorecard_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {
        "profile": "stagehand-browser-use-inspired-browser-escalation-profile-v1",
        "input_run_count": 3,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.browser_escalation_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = routes_generated_scripts.list_browser_escalation_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_list_repair_readiness_scorecard_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {
        "profile": "guardrails-instructor-inspired-generated-repair-readiness-profile-v1",
        "input_run_count": 3,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.repair_readiness_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_repair_readiness_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_list_generated_repair_plan_returns_recent_compact_plan() -> None:
    db = MagicMock()
    expected = {
        "profile": "guardrails-instructor-inspired-generated-repair-plan-v1",
        "plan_status": "ready",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.generated_repair_plan",
        return_value=expected,
    ) as mock_plan:
        result = list_generated_repair_plan(limit=25, db=db)

    assert result == expected
    mock_plan.assert_called_once_with(db, limit=25)


def test_list_promotion_readiness_profile_returns_recent_compact_profile() -> None:
    db = MagicMock()
    expected = {
        "profile": "great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1",
        "script_count": 2,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.promotion_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = list_promotion_readiness_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_list_generated_script_runs_rejects_out_of_range_limit_before_service() -> None:
    db = MagicMock()
    list_runs = getattr(routes_generated_scripts, "list_generated_script_runs", None)

    with patch("webarchiver.api.routes_generated_scripts.run_service.list_generated_script_runs") as mock_list:
        try:
            list_runs(limit=101, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "limit must be between 1 and 100"
        else:
            raise AssertionError("expected 400")

    mock_list.assert_not_called()


def test_get_generated_script_run_returns_404_for_missing_run() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.run_service.get_generated_script_run", return_value=None):
        try:
            get_generated_script_run(404, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated script run not found"
        else:
            raise AssertionError("expected 404")
