from datetime import datetime, timezone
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
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_sample_manifest_profile", None))
    assert callable(getattr(routes_generated_scripts, "record_generated_crawler_learning_sample_label", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_sample_label_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_holdout_label_readiness_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_label_studio_task_export_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_holdout_dataset_package_profile", None))
    assert callable(getattr(routes_generated_scripts, "record_generated_crawler_learning_snapshot_manifest", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_snapshot_manifest_profile", None))
    assert callable(getattr(routes_generated_scripts, "enqueue_generated_crawler_learning_snapshot_export_work_items", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_snapshot_export_work_item_profile", None))
    assert callable(getattr(routes_generated_scripts, "claim_next_generated_crawler_learning_snapshot_export_work_item", None))
    assert callable(getattr(routes_generated_scripts, "heartbeat_generated_crawler_learning_snapshot_export_work_item", None))
    assert callable(getattr(routes_generated_scripts, "complete_generated_crawler_learning_snapshot_export_work_item", None))
    assert callable(getattr(routes_generated_scripts, "reclaim_expired_generated_crawler_learning_snapshot_export_work_items", None))
    assert callable(getattr(routes_generated_scripts, "process_claimed_generated_crawler_learning_snapshot_export_work_item", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_snapshot_export_result_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_crawler_learning_snapshot_export_artifact_fixity_profile", None))
    assert callable(getattr(routes_generated_scripts, "record_generated_crawler_learning_snapshot_export_artifact_fixity", None))
    assert callable(getattr(routes_generated_scripts, "list_prompt_model_offline_replay_execution_plan_profile", None))
    assert callable(getattr(routes_generated_scripts, "run_generated_crawler_learning_snapshot_export_worker_tick", None))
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
    assert callable(getattr(routes_generated_scripts, "create_generated_site_crawler", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawlers", None))
    assert callable(getattr(routes_generated_scripts, "record_due_generated_site_crawler_schedule_requests", None))
    assert callable(getattr(routes_generated_scripts, "tick_generated_site_crawler_schedule_worker", None))
    assert callable(getattr(routes_generated_scripts, "advance_generated_site_crawler_schedule_cursor", None))
    assert callable(getattr(routes_generated_scripts, "record_generated_site_crawler_useful_payload", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawler_payload_storage_pressure_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawler_payload_schema_compatibility_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawler_payload_lsh_candidate_profile", None))
    assert callable(
        getattr(
            routes_generated_scripts,
            "list_generated_site_crawler_payload_lsh_similarity_verification_profile",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "record_generated_site_crawler_payload_lsh_similarity_verifications",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "list_generated_site_crawler_payload_similarity_storage_gate_preview",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "list_generated_site_crawler_payload_field_similarity_candidate_profile",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "list_generated_site_crawler_payload_field_similarity_storage_gate_preview",
            None,
        )
    )
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawler_payload_quality_trend_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawler_payload_quality_alert_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawler_payload_quality_runbook_profile", None))
    assert callable(
        getattr(routes_generated_scripts, "list_generated_site_crawler_payload_quality_prometheus_metrics", None)
    )
    assert callable(
        getattr(routes_generated_scripts, "list_generated_site_crawler_payload_quality_prometheus_alert_rules", None)
    )
    assert callable(
        getattr(routes_generated_scripts, "list_generated_site_crawler_payload_quality_webhook_payload_profile", None)
    )
    assert callable(
        getattr(routes_generated_scripts, "enqueue_generated_site_crawler_payload_quality_alert_notification", None)
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "list_generated_site_crawler_payload_quality_alert_notification_queue_profile",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "list_generated_site_crawler_payload_quality_alert_notification_queue_alert_profile",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "claim_next_generated_site_crawler_payload_quality_alert_notification",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "reclaim_expired_generated_site_crawler_payload_quality_alert_notification_claims",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "record_generated_site_crawler_payload_quality_alert_notification_delivery_result",
            None,
        )
    )
    assert callable(
        getattr(routes_generated_scripts, "list_generated_site_crawler_payload_selector_drift_repair_profile", None)
    )
    assert callable(getattr(routes_generated_scripts, "list_generated_site_crawler_selector_repair_policy_profile", None))
    assert callable(
        getattr(routes_generated_scripts, "enqueue_generated_site_crawler_selector_drift_repair_requests", None)
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "process_claimed_generated_site_crawler_selector_drift_repair_request",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "get_generated_site_crawler_selector_drift_repair_trial_profile",
            None,
        )
    )
    assert callable(
        getattr(
            routes_generated_scripts,
            "get_generated_site_crawler_selector_drift_candidate_selector_trial_profile",
            None,
        )
    )
    assert callable(getattr(routes_generated_scripts, "get_generated_site_crawler_frontier_result_handoff_profile", None))
    assert callable(getattr(routes_generated_scripts, "get_generated_site_crawler_frontier_payload_writer_candidate_profile", None))
    assert callable(getattr(routes_generated_scripts, "write_next_generated_site_crawler_frontier_payload_candidate", None))
    assert callable(getattr(routes_generated_scripts, "list_prompt_model_evaluation_scorecard", None))
    assert callable(getattr(routes_generated_scripts, "list_prompt_model_rollback_advisory_preview", None))
    assert callable(getattr(routes_generated_scripts, "record_prompt_model_rollout_decision", None))
    assert callable(getattr(routes_generated_scripts, "list_prompt_model_rollout_decision_profile", None))
    assert callable(getattr(routes_generated_scripts, "enqueue_prompt_model_offline_replay_work_items", None))
    assert callable(getattr(routes_generated_scripts, "claim_next_prompt_model_offline_replay_work_item", None))
    assert callable(getattr(routes_generated_scripts, "heartbeat_prompt_model_offline_replay_work_item", None))
    assert callable(getattr(routes_generated_scripts, "complete_prompt_model_offline_replay_work_item", None))
    assert callable(getattr(routes_generated_scripts, "record_prompt_model_offline_replay_result", None))
    assert callable(getattr(routes_generated_scripts, "process_claimed_prompt_model_offline_replay_work_item", None))
    assert callable(getattr(routes_generated_scripts, "run_prompt_model_offline_replay_worker_tick", None))
    assert callable(getattr(routes_generated_scripts, "reclaim_expired_prompt_model_offline_replay_work_items", None))
    assert callable(getattr(routes_generated_scripts, "list_prompt_model_offline_replay_result_profile", None))
    assert callable(getattr(routes_generated_scripts, "list_prompt_model_offline_replay_rollout_gate_profile", None))
    assert callable(getattr(routes_generated_scripts, "run_prompt_model_offline_replay_rollout_decision_controller", None))
    assert callable(getattr(routes_generated_scripts, "list_prompt_model_offline_replay_work_item_profile", None))
    assert callable(getattr(routes_generated_scripts, "get_generated_site_crawler", None))
    assert callable(getattr(routes_generated_scripts, "review_generated_site_crawler", None))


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


def test_create_generated_script_enforces_enabled_ai_token_quota_before_workflow() -> None:
    db = MagicMock()
    quota_profile = {
        "profile": "openai-responses-generated-ai-call-token-quota-enforcement-v1",
        "decision": "allowed",
    }

    with patch.dict(
        "os.environ",
        {
            "WEBARCHIVER_AI_TOKEN_QUOTA_ENFORCEMENT_ENABLED": "true",
            "WEBARCHIVER_AI_TOKEN_QUOTA_MAX_TOKENS": "1000",
            "WEBARCHIVER_AI_TOKEN_QUOTA_WINDOW_SECONDS": "3600",
            "WEBARCHIVER_AI_TOKEN_QUOTA_REQUEST_ESTIMATE_TOKENS": "250",
        },
    ):
        with patch(
            "webarchiver.api.routes_generated_scripts.run_service.enforce_ai_call_token_quota",
            return_value=quota_profile,
        ) as mock_enforce:
            with patch(
                "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
                return_value={"script_id": 3},
            ) as mock_create:
                result = create_generated_script({"samples": [{"url": "https://example.com"}]}, db)

    assert result == {"script_id": 3}
    mock_enforce.assert_called_once_with(
        db,
        max_tokens=1000,
        window_seconds=3600,
        requested_tokens=250,
    )
    mock_create.assert_called_once()


def test_create_generated_script_blocks_over_ai_token_quota_before_workflow() -> None:
    db = MagicMock()
    quota_profile = {
        "profile": "openai-responses-generated-ai-call-token-quota-enforcement-v1",
        "decision": "blocked",
        "used_tokens": 900,
        "requested_tokens": 250,
        "max_tokens": 1000,
    }

    with patch.dict(
        "os.environ",
        {
            "WEBARCHIVER_AI_TOKEN_QUOTA_ENFORCEMENT_ENABLED": "true",
            "WEBARCHIVER_AI_TOKEN_QUOTA_MAX_TOKENS": "1000",
        },
    ):
        with patch(
            "webarchiver.api.routes_generated_scripts.run_service.enforce_ai_call_token_quota",
            return_value=quota_profile,
        ) as mock_enforce:
            with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial") as mock_create:
                try:
                    create_generated_script({"samples": [{"url": "https://example.com"}]}, db)
                except routes_generated_scripts.HTTPException as exc:
                    assert exc.status_code == 429
                    assert exc.detail == quota_profile
                else:
                    raise AssertionError("expected HTTPException")

    mock_enforce.assert_called_once_with(
        db,
        max_tokens=1000,
        window_seconds=3600,
        requested_tokens=0,
    )
    mock_create.assert_not_called()


def test_create_generated_script_enforces_enabled_ai_budget_approval_before_workflow() -> None:
    db = MagicMock()
    approval_profile = {
        "profile": "openai-responses-generated-ai-budget-approval-enforcement-v1",
        "decision": "allowed",
    }

    with patch.dict(
        "os.environ",
        {
            "WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED": "true",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE": "generatedscripts",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_TOKENS": "300",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_COST": "1.25",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_LOOKBACK_SECONDS": "7200",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_LIMIT": "50",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_PROVIDER": " claude ",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_MODEL": "claude-sonnet-4",
        },
    ):
        with patch(
            "webarchiver.api.routes_generated_scripts.run_service.enforce_ai_budget_approval",
            return_value=approval_profile,
        ) as mock_approval:
            with patch(
                "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
                return_value={"script_id": 4},
            ) as mock_create:
                result = create_generated_script({"samples": [{"url": "https://example.com"}]}, db)

    assert result == {"script_id": 4}
    mock_approval.assert_not_called()
    mock_create.assert_called_once()
    _, create_kwargs = mock_create.call_args
    gate_fn = create_kwargs["provider_call_gate_fn"]
    with patch.dict(
        "os.environ",
        {
            "WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE": "generatedscripts",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_TOKENS": "300",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_REQUEST_ESTIMATE_COST": "1.25",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_LOOKBACK_SECONDS": "7200",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_LIMIT": "50",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_PROVIDER": " claude ",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_MODEL": "claude-sonnet-4",
        },
    ):
        with patch(
            "webarchiver.api.routes_generated_scripts.run_service.enforce_ai_budget_approval",
            return_value=approval_profile,
        ) as mock_gate_approval:
            gate_fn(db, "profile")
    mock_gate_approval.assert_called_once_with(
        db,
        budget_scope="generatedscripts",
        requested_tokens=300,
        requested_cost=1.25,
        provider="claude",
        model="claude-sonnet-4",
        provider_stage="profile",
        lookback_seconds=7200,
        approval_limit=50,
    )


def test_create_generated_script_blocks_missing_ai_budget_approval_before_provider_call() -> None:
    db = MagicMock()
    approval_profile = {
        "profile": "openai-responses-generated-ai-budget-approval-enforcement-v1",
        "decision": "blocked",
        "block_reasons": ["missing_active_approved_budget"],
    }

    with patch.dict(
        "os.environ",
        {
            "WEBARCHIVER_AI_BUDGET_APPROVAL_ENFORCEMENT_ENABLED": "true",
            "WEBARCHIVER_AI_BUDGET_APPROVAL_SCOPE": "generatedscripts",
            "WEBARCHIVER_AI_TOKEN_QUOTA_REQUEST_ESTIMATE_TOKENS": "250",
        },
    ):
        with patch(
            "webarchiver.api.routes_generated_scripts.run_service.enforce_ai_budget_approval",
            return_value=approval_profile,
        ) as mock_approval:
            def _create_side_effect(_db, **kwargs):
                kwargs["provider_call_gate_fn"](_db, "profile")
                return {"script_id": 5}

            with patch(
                "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
                side_effect=_create_side_effect,
            ) as mock_create:
                try:
                    create_generated_script({"samples": [{"url": "https://example.com"}]}, db)
                except routes_generated_scripts.HTTPException as exc:
                    assert exc.status_code == 429
                    assert exc.detail == approval_profile
                else:
                    raise AssertionError("expected HTTPException")

    mock_approval.assert_called_once_with(
        db,
        budget_scope="generatedscripts",
        requested_tokens=250,
        requested_cost=0.0,
        provider=None,
        model=None,
        provider_stage="profile",
        lookback_seconds=3600,
        approval_limit=1000,
    )
    mock_create.assert_called_once()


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


def test_ai_call_usage_scorecard_route_uses_bounded_limit_and_token_budget() -> None:
    from webarchiver.api.routes_generated_scripts import list_ai_call_usage_scorecard

    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-call-usage-scorecard-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.ai_call_usage_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = list_ai_call_usage_scorecard(
            limit=25,
            token_budget=1000,
            input_token_price_usd_per_million=2.5,
            output_token_price_usd_per_million=10.0,
            db=db,
        )

    assert result == expected
    mock_scorecard.assert_called_once_with(
        db,
        limit=25,
        token_budget=1000,
        input_token_price_usd_per_million=2.5,
        output_token_price_usd_per_million=10.0,
    )


def test_prompt_model_evaluation_scorecard_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-evaluation-scorecard-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_evaluation_scorecard",
        return_value=expected,
    ) as mock_scorecard:
        result = routes_generated_scripts.list_prompt_model_evaluation_scorecard(limit=25, db=db)

    assert result == expected
    mock_scorecard.assert_called_once_with(db, limit=25)


def test_prompt_model_rollback_advisory_preview_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-rollback-advisory-preview-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_rollback_advisory_preview",
        return_value=expected,
    ) as mock_preview:
        result = routes_generated_scripts.list_prompt_model_rollback_advisory_preview(limit=25, db=db)

    assert result == expected
    mock_preview.assert_called_once_with(db, limit=25)


def test_prompt_model_rollout_decision_record_route_delegates_compact_payload() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_prompt_model_rollout_decision",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_prompt_model_rollout_decision(
            {
                "prompt_key": "webarchiver.generated_spec_v1",
                "prompt_version": "2026-05-12.2",
                "prompt_schema_name": "webarchiver_generated_spec_v1",
                "model": "gpt-5.5",
                "provider": "claude",
                "decision": "rollback",
                "target_prompt_version": "2026-05-12.1",
                "evidence_source": "rollback_advisory_preview",
                "evidence_window_run_count": 2,
                "benchmark_pass_rate": 0.25,
                "accepted_run_count": 0,
                "needs_review_run_count": 1,
                "rejected_run_count": 0,
                "total_repair_attempt_count": 2,
                "decision_reason": "benchmark_regression",
                "decided_by": "operator@example.com",
                "source": "ticket-123",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once()
    _, kwargs = mock_record.call_args
    assert kwargs["prompt_key"] == "webarchiver.generated_spec_v1"
    assert kwargs["decision"] == "rollback"
    assert kwargs["target_prompt_version"] == "2026-05-12.1"
    assert kwargs["benchmark_pass_rate"] == 0.25
    assert kwargs["decided_by"] == "operator@example.com"


def test_prompt_model_rollout_decision_record_route_rejects_missing_decision_before_service() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.run_service.record_prompt_model_rollout_decision") as mock_record:
        try:
            routes_generated_scripts.record_prompt_model_rollout_decision(
                {
                    "prompt_key": "webarchiver.generated_spec_v1",
                    "prompt_version": "2026-05-12.2",
                    "prompt_schema_name": "webarchiver_generated_spec_v1",
                    "model": "gpt-5.5",
                },
                db=db,
            )
        except routes_generated_scripts.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "decision is required"
        else:
            raise AssertionError("expected HTTPException")

    mock_record.assert_not_called()


def test_prompt_model_rollout_decision_profile_route_uses_bounded_limit_and_filters() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_rollout_decision_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_prompt_model_rollout_decision_profile(
            limit=25,
            prompt_key="webarchiver.generated_spec_v1",
            model="gpt-5.5",
            decision_status="recorded",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
        decision_status="recorded",
    )


def test_prompt_model_offline_replay_work_items_enqueue_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.enqueue_prompt_model_offline_replay_work_items",
        return_value=expected,
    ) as mock_enqueue:
        result = routes_generated_scripts.enqueue_prompt_model_offline_replay_work_items(limit=25, db=db)

    assert result == expected
    mock_enqueue.assert_called_once_with(db, limit=25)


def test_prompt_model_offline_replay_work_item_profile_route_uses_bounded_limit_and_filters() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_offline_replay_work_item_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_prompt_model_offline_replay_work_item_profile(
            limit=25,
            replay_status="pending",
            prompt_key="webarchiver.generated_spec_v1",
            model="gpt-5.5",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        replay_status="pending",
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
    )


def test_prompt_model_offline_replay_work_item_claim_next_route_uses_worker_and_timeout() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-claim-next-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_prompt_model_offline_replay_work_item",
        return_value=expected,
    ) as mock_claim:
        result = routes_generated_scripts.claim_next_prompt_model_offline_replay_work_item(
            {"worker_id": "offline-worker-1", "visibility_timeout_seconds": 120},
            db=db,
        )

    assert result == expected
    mock_claim.assert_called_once_with(
        db,
        worker_id="offline-worker-1",
        visibility_timeout_seconds=120,
    )


def test_prompt_model_offline_replay_work_item_heartbeat_route_uses_token_and_progress() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-heartbeat-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.heartbeat_prompt_model_offline_replay_work_item",
        return_value=expected,
    ) as mock_heartbeat:
        result = routes_generated_scripts.heartbeat_prompt_model_offline_replay_work_item(
            901,
            {
                "worker_id": "offline-worker-1",
                "claim_token": "claim-token",
                "worker_stage": "running_replay",
                "progress_summary": {"completed_sample_count": 1},
            },
            db=db,
        )

    assert result == expected
    mock_heartbeat.assert_called_once_with(
        db,
        work_item_id=901,
        worker_id="offline-worker-1",
        claim_token="claim-token",
        worker_stage="running_replay",
        progress_summary={"completed_sample_count": 1},
    )


def test_prompt_model_offline_replay_work_item_complete_route_uses_token_and_summary() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-completion-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.complete_prompt_model_offline_replay_work_item",
        return_value=expected,
    ) as mock_complete:
        result = routes_generated_scripts.complete_prompt_model_offline_replay_work_item(
            901,
            {
                "worker_id": "offline-worker-1",
                "claim_token": "claim-token",
                "completion_status": "completed",
                "completion_summary": {"score_pass_count": 2},
            },
            db=db,
        )

    assert result == expected
    mock_complete.assert_called_once_with(
        db,
        work_item_id=901,
        worker_id="offline-worker-1",
        claim_token="claim-token",
        completion_status="completed",
        completion_summary={"score_pass_count": 2},
    )


def test_prompt_model_offline_replay_work_item_reclaim_route_uses_limit_and_attempts() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-work-item-expired-claim-reclaim-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.reclaim_expired_prompt_model_offline_replay_work_items",
        return_value=expected,
    ) as mock_reclaim:
        result = routes_generated_scripts.reclaim_expired_prompt_model_offline_replay_work_items(
            {"limit": 25, "max_attempt_count": 4},
            db=db,
        )

    assert result == expected
    mock_reclaim.assert_called_once_with(
        db,
        limit=25,
        max_attempt_count=4,
    )


def test_prompt_model_offline_replay_result_record_route_uses_token_and_counts() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-result-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_prompt_model_offline_replay_result",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_prompt_model_offline_replay_result(
            901,
            {
                "worker_id": "offline-worker-1",
                "claim_token": "claim-token",
                "result_status": "passed",
                "replayed_sample_count": 10,
                "passed_sample_count": 9,
                "failed_sample_count": 1,
                "error_count": 0,
                "evidence_source": "offline_replay_worker",
                "artifact_digest_prefix": "abcdef",
                "result_summary": {"score_pass_count": 9},
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        work_item_id=901,
        worker_id="offline-worker-1",
        claim_token="claim-token",
        result_status="passed",
        replayed_sample_count=10,
        passed_sample_count=9,
        failed_sample_count=1,
        error_count=0,
        evidence_source="offline_replay_worker",
        artifact_digest_prefix="abcdef",
        result_summary={"score_pass_count": 9},
    )


def test_prompt_model_offline_replay_process_claimed_route_uses_token_and_threshold() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-process-claimed-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.process_claimed_prompt_model_offline_replay_work_item",
        return_value=expected,
    ) as mock_process:
        result = routes_generated_scripts.process_claimed_prompt_model_offline_replay_work_item(
            901,
            {
                "worker_id": "offline-worker-1",
                "claim_token": "claim-token",
                "complete": True,
                "min_pass_rate": 0.9,
            },
            db=db,
        )

    assert result == expected
    mock_process.assert_called_once_with(
        db,
        work_item_id=901,
        worker_id="offline-worker-1",
        claim_token="claim-token",
        complete=True,
        min_pass_rate=0.9,
    )


def test_prompt_model_offline_replay_worker_tick_route_uses_worker_timeout_and_threshold() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-inspired-generated-prompt-model-offline-replay-worker-tick-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_offline_replay_worker_tick",
        return_value=expected,
    ) as mock_tick:
        result = routes_generated_scripts.run_prompt_model_offline_replay_worker_tick(
            {
                "worker_id": "offline-worker-1",
                "visibility_timeout_seconds": 120,
                "complete": True,
                "min_pass_rate": 0.9,
            },
            db=db,
        )

    assert result == expected
    mock_tick.assert_called_once_with(
        db,
        worker_id="offline-worker-1",
        visibility_timeout_seconds=120,
        complete=True,
        min_pass_rate=0.9,
    )


def test_prompt_model_offline_replay_result_profile_route_uses_bounded_limit_and_filters() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-result-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_offline_replay_result_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_prompt_model_offline_replay_result_profile(
            limit=25,
            result_status="passed",
            prompt_key="webarchiver.generated_spec_v1",
            model="gpt-5.5",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        result_status="passed",
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
    )


def test_prompt_model_offline_replay_rollout_gate_profile_route_uses_thresholds() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-rollout-gate-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_offline_replay_rollout_gate_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_prompt_model_offline_replay_rollout_gate_profile(
            limit=25,
            prompt_key="webarchiver.generated_spec_v1",
            model="gpt-5.5",
            min_result_count=2,
            min_replayed_sample_count=10,
            min_pass_rate=0.9,
            max_error_rate=0.1,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        prompt_key="webarchiver.generated_spec_v1",
        model="gpt-5.5",
        min_result_count=2,
        min_replayed_sample_count=10,
        min_pass_rate=0.9,
        max_error_rate=0.1,
    )


def test_prompt_model_offline_replay_rollout_decision_controller_route_uses_apply_and_thresholds() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-evidently-inspired-generated-prompt-model-offline-replay-rollout-decision-controller-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_offline_replay_rollout_decision_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_prompt_model_offline_replay_rollout_decision_controller(
            {
                "prompt_key": "webarchiver.generated_spec_v1",
                "prompt_version": "2026-05-12.good",
                "prompt_schema_name": "webarchiver_generated_spec_v1",
                "model": "gpt-5.5",
                "apply": True,
                "decision": "promote",
                "decided_by": "operator@example.com",
                "limit": 25,
                "min_result_count": 2,
                "min_replayed_sample_count": 10,
                "min_pass_rate": 0.9,
                "max_error_rate": 0.1,
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once_with(
        db,
        prompt_key="webarchiver.generated_spec_v1",
        prompt_version="2026-05-12.good",
        prompt_schema_name="webarchiver_generated_spec_v1",
        model="gpt-5.5",
        apply=True,
        decision="promote",
        decided_by="operator@example.com",
        limit=25,
        min_result_count=2,
        min_replayed_sample_count=10,
        min_pass_rate=0.9,
        max_error_rate=0.1,
    )


def test_prompt_model_offline_replay_execution_plan_profile_route_uses_holdout_gate_inputs() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-delta-inspired-generated-prompt-model-offline-replay-execution-plan-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.prompt_model_offline_replay_execution_plan_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_prompt_model_offline_replay_execution_plan_profile(
            limit=25,
            replay_status="pending",
            min_label_coverage_ratio=0.75,
            min_holdout_sample_count=3,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        replay_status="pending",
        min_label_coverage_ratio=0.75,
        min_holdout_sample_count=3,
    )


def test_ai_call_quota_ledger_record_route_uses_bounded_limit() -> None:
    from webarchiver.api.routes_generated_scripts import record_ai_call_quota_ledger

    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-call-quota-ledger-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_ai_call_quota_ledger",
        return_value=expected,
    ) as mock_record:
        result = record_ai_call_quota_ledger(limit=25, db=db)

    assert result == expected
    mock_record.assert_called_once_with(db, limit=25)


def test_ai_provider_price_version_record_route_delegates_sanitized_payload() -> None:
    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-provider-price-version-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_ai_provider_price_version",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_ai_provider_price_version(
            {
                "provider": "claude",
                "model": "claude-sonnet-4",
                "price_version": "2026-05-25",
                "input_token_price_per_million": 3.0,
                "output_token_price_per_million": 15.0,
                "currency": "USD",
                "effective_from": "2026-05-25T00:00:00+00:00",
                "source": "operator",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once()
    _, kwargs = mock_record.call_args
    assert kwargs["provider"] == "claude"
    assert kwargs["model"] == "claude-sonnet-4"
    assert kwargs["price_version"] == "2026-05-25"
    assert kwargs["input_token_price_per_million"] == 3.0
    assert kwargs["output_token_price_per_million"] == 15.0
    assert kwargs["effective_from"].isoformat() == "2026-05-25T00:00:00+00:00"


def test_ai_provider_price_version_record_route_rejects_missing_price_before_service() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.run_service.record_ai_provider_price_version") as mock_record:
        try:
            routes_generated_scripts.record_ai_provider_price_version(
                {
                    "provider": "claude",
                    "model": "claude-sonnet-4",
                    "price_version": "2026-05-25",
                    "output_token_price_per_million": 15.0,
                },
                db=db,
            )
        except routes_generated_scripts.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "input_token_price_per_million is required"
        else:
            raise AssertionError("expected HTTPException")

    mock_record.assert_not_called()


def test_ai_provider_price_table_profile_route_uses_bounded_limit_and_filters() -> None:
    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-provider-price-table-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.ai_provider_price_table_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_ai_provider_price_table_profile(
            limit=25,
            provider=" claude ",
            model="claude-sonnet-4",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        provider="claude",
        model="claude-sonnet-4",
    )


def test_ai_provider_billing_reconciliation_record_route_delegates_sanitized_summary() -> None:
    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-provider-billing-reconciliation-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_ai_provider_billing_reconciliation",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_ai_provider_billing_reconciliation(
            {
                "provider": "claude",
                "billing_period_start": "2026-05-01T00:00:00+00:00",
                "billing_period_end": "2026-06-01T00:00:00+00:00",
                "provider_billed_cost": 4.5,
                "currency": "USD",
                "source": "provider-invoice-summary",
                "ledger_limit": 500,
                "tolerance_cost": 0.05,
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once()
    _, kwargs = mock_record.call_args
    assert kwargs["provider"] == "claude"
    assert kwargs["billing_period_start"].isoformat() == "2026-05-01T00:00:00+00:00"
    assert kwargs["billing_period_end"].isoformat() == "2026-06-01T00:00:00+00:00"
    assert kwargs["provider_billed_cost"] == 4.5
    assert kwargs["currency"] == "USD"
    assert kwargs["source"] == "provider-invoice-summary"
    assert kwargs["ledger_limit"] == 500
    assert kwargs["tolerance_cost"] == 0.05


def test_ai_provider_billing_reconciliation_record_route_rejects_missing_period_before_service() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.run_service.record_ai_provider_billing_reconciliation") as mock_record:
        try:
            routes_generated_scripts.record_ai_provider_billing_reconciliation(
                {
                    "provider": "claude",
                    "billing_period_end": "2026-06-01T00:00:00+00:00",
                    "provider_billed_cost": 4.5,
                },
                db=db,
            )
        except routes_generated_scripts.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "billing_period_start is required"
        else:
            raise AssertionError("expected HTTPException")

    mock_record.assert_not_called()


def test_ai_budget_approval_record_route_delegates_sanitized_payload() -> None:
    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-budget-approval-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_ai_budget_approval",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_ai_budget_approval(
            {
                "budget_scope": " generatedscripts ",
                "token_budget": 1000,
                "cost_budget": 25.5,
                "provider": " claude ",
                "model": "claude-sonnet-4",
                "currency": "usd",
                "budget_period_start": "2026-05-01T00:00:00+00:00",
                "budget_period_end": "2026-06-01T00:00:00+00:00",
                "approval_status": "approved",
                "requested_by": " requester@example.com ",
                "approved_by": " approver@example.com ",
                "source": "operator-ticket",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once()
    _, kwargs = mock_record.call_args
    assert kwargs["budget_scope"] == "generatedscripts"
    assert kwargs["token_budget"] == 1000
    assert kwargs["cost_budget"] == 25.5
    assert kwargs["provider"] == "claude"
    assert kwargs["currency"] == "usd"
    assert kwargs["budget_period_start"].isoformat() == "2026-05-01T00:00:00+00:00"
    assert kwargs["requested_by"] == "requester@example.com"
    assert kwargs["approved_by"] == "approver@example.com"


def test_ai_budget_approval_record_route_rejects_missing_budget_before_service() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.run_service.record_ai_budget_approval") as mock_record:
        try:
            routes_generated_scripts.record_ai_budget_approval(
                {
                    "budget_scope": "generatedscripts",
                    "token_budget": 0,
                    "cost_budget": 0.0,
                },
                db=db,
            )
        except routes_generated_scripts.HTTPException as exc:
            assert exc.status_code == 400
            assert exc.detail == "token_budget or cost_budget is required"
        else:
            raise AssertionError("expected HTTPException")

    mock_record.assert_not_called()


def test_ai_budget_approval_profile_route_uses_bounded_limit_and_filters() -> None:
    db = MagicMock()
    expected = {"profile": "openai-responses-generated-ai-budget-approval-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.ai_budget_approval_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_ai_budget_approval_profile(
            limit=25,
            budget_scope=" generatedscripts ",
            approval_status=" approved ",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        budget_scope="generatedscripts",
        approval_status="approved",
    )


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


def test_create_generated_site_crawler_route_delegates_compact_registry_payload() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-registry-v1", "id": 9}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.create_site_crawler",
        return_value=expected,
    ) as mock_create:
        result = routes_generated_scripts.create_generated_site_crawler(
            {
                "crawler_key": "example.com:snn",
                "script_id": 12,
                "apex_domain_id": 7,
                "latest_run_id": 30,
                "site_name": "Example",
                "owner": "ops",
                "scope": {"apex_domain": "example.com"},
                "seed_urls": ["https://example.com/blog"],
                "topic_objective": {"topic": "snn"},
                "schedule": {"interval_hours": 24},
                "field_schema": {"fields": ["title"]},
                "quality_slo": {"min_saved_information_hit_rate": 0.8},
                "storage_policy": {
                    "single_primary_payload": True,
                    "primary_payload_pointer_field": "payload_storage_key",
                    "db_inline_primary_payload_allowed": False,
                    "payload_kind": "ai_useful_payload",
                    "max_payload_bytes": 4096,
                    "max_template_noise_ratio": 0.2,
                },
                "metadata": {"source": "test"},
                "next_due_at": "2026-05-23T10:00:00Z",
            },
            db,
        )

    assert result == expected
    mock_create.assert_called_once()
    _, kwargs = mock_create.call_args
    assert kwargs["crawler_key"] == "example.com:snn"
    assert kwargs["script_id"] == 12
    assert kwargs["scope"] == {"apex_domain": "example.com"}
    assert kwargs["seed_urls"] == ["https://example.com/blog"]
    assert kwargs["storage_policy"]["primary_payload_pointer_field"] == "payload_storage_key"
    assert kwargs["next_due_at"] == datetime(2026, 5, 23, 10, 0, tzinfo=timezone.utc)


def test_create_generated_site_crawler_route_maps_service_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.create_site_crawler",
        side_effect=ValueError("storage_policy.single_primary_payload must be true"),
    ) as mock_create:
        try:
            routes_generated_scripts.create_generated_site_crawler(
                {
                    "crawler_key": "example.com:snn",
                    "script_id": 12,
                    "scope": {"apex_domain": "example.com"},
                    "topic_objective": {"topic": "snn"},
                    "schedule": {"interval_hours": 24},
                    "quality_slo": {},
                    "storage_policy": {"single_primary_payload": False},
                },
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "storage_policy.single_primary_payload must be true"
        else:
            raise AssertionError("expected 400")

    mock_create.assert_called_once()


def test_list_generated_site_crawlers_route_uses_filters_and_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-registry-v1", "crawlers": []}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.list_site_crawlers",
        return_value=expected,
    ) as mock_list:
        result = routes_generated_scripts.list_generated_site_crawlers(
            limit=25,
            status="active",
            schedule_status="active",
            review_status="approved",
            db=db,
        )

    assert result == expected
    mock_list.assert_called_once_with(
        db,
        limit=25,
        status="active",
        schedule_status="active",
        review_status="approved",
    )


def test_record_due_generated_site_crawler_schedule_requests_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-schedule-request-ledger-v1", "requests": []}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_due_schedule_requests",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_due_generated_site_crawler_schedule_requests(limit=25, db=db)

    assert result == expected
    mock_record.assert_called_once_with(db, limit=25)


def test_tick_generated_site_crawler_schedule_worker_route_delegates_worker_claim() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-schedule-worker-tick-v1", "tick_result": "claimed"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.schedule_worker_tick",
        return_value=expected,
    ) as mock_tick:
        result = routes_generated_scripts.tick_generated_site_crawler_schedule_worker(
            {"worker_id": "site-worker-a", "visibility_timeout_seconds": 45},
            db=db,
        )

    assert result == expected
    mock_tick.assert_called_once_with(
        db,
        worker_id="site-worker-a",
        visibility_timeout_seconds=45,
    )


def test_tick_generated_site_crawler_schedule_worker_route_rejects_invalid_payload_before_service() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.schedule_worker_tick",
    ) as mock_tick:
        try:
            routes_generated_scripts.tick_generated_site_crawler_schedule_worker(
                {"worker_id": " ", "visibility_timeout_seconds": 45},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "worker_id is required"
        else:
            raise AssertionError("expected 400")

    mock_tick.assert_not_called()


def test_advance_generated_site_crawler_schedule_cursor_route_delegates_gate() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-schedule-cursor-advancement-v1", "advancement_status": "advanced"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.advance_schedule_cursor_from_request",
        return_value=expected,
    ) as mock_advance:
        result = routes_generated_scripts.advance_generated_site_crawler_schedule_cursor(
            601,
            {"advanced_at": "2026-05-23T10:20:00Z"},
            db,
        )

    assert result == expected
    mock_advance.assert_called_once()
    _, kwargs = mock_advance.call_args
    assert kwargs["request_id"] == 601
    assert kwargs["now"] == datetime(2026, 5, 23, 10, 20, tzinfo=timezone.utc)


def test_advance_generated_site_crawler_schedule_cursor_route_maps_service_errors() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.advance_schedule_cursor_from_request",
        side_effect=LookupError("generated site crawler schedule request not found"),
    ):
        try:
            routes_generated_scripts.advance_generated_site_crawler_schedule_cursor(404, {}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler schedule request not found"
        else:
            raise AssertionError("expected 404")

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.advance_schedule_cursor_from_request",
        side_effect=ValueError("request_id must be a positive integer"),
    ):
        try:
            routes_generated_scripts.advance_generated_site_crawler_schedule_cursor(0, {}, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "request_id must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_record_generated_site_crawler_useful_payload_route_delegates_policy_gate() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-useful-payload-writer-v1", "storage_decision": "stored"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_useful_payload",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_site_crawler_useful_payload(
            41,
            {
                "generated_run_id": 30,
                "payload": {"title": "Useful"},
                "content_type": "application/json",
                "idempotency_key": "capture-99",
                "source_capture_kind": "get",
                "source_capture_id": 99,
                "template_noise_ratio": 0.1,
                "source_response_digest": "sha256:" + ("a" * 64),
                "schema_version": "schema-v1",
                "selector_version": "selector-v1",
                "provenance": {"source_response": "sha256:" + ("a" * 64)},
                "storage_skip_decision": False,
            },
            db,
        )

    assert result == expected
    mock_record.assert_called_once()
    _, kwargs = mock_record.call_args
    assert kwargs["crawler_id"] == 41
    assert kwargs["generated_run_id"] == 30
    assert kwargs["payload"] == b'{"title":"Useful"}'
    assert kwargs["content_type"] == "application/json"
    assert kwargs["idempotency_key"] == "capture-99"
    assert kwargs["source_capture_kind"] == "get"
    assert kwargs["source_capture_id"] == 99
    assert kwargs["template_noise_ratio"] == 0.1
    assert kwargs["storage_skip_decision"] is False


def test_record_generated_site_crawler_useful_payload_route_maps_service_errors() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_useful_payload",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.record_generated_site_crawler_useful_payload(
                404,
                {"generated_run_id": 30, "payload": "useful"},
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_useful_payload",
        side_effect=ValueError("payload_size_exceeds_policy"),
    ):
        try:
            routes_generated_scripts.record_generated_site_crawler_useful_payload(
                41,
                {"generated_run_id": 30, "payload": "useful"},
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "payload_size_exceeds_policy"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_storage_pressure_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-storage-pressure-profile-v1",
        "sampled_payload_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_storage_pressure_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_storage_pressure_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, site_crawler_id=41, generated_run_id=30)


def test_list_generated_site_crawler_payload_storage_pressure_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_storage_pressure_profile",
        side_effect=ValueError("site_crawler_id must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_storage_pressure_profile(
                limit=20,
                site_crawler_id=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "site_crawler_id must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_schema_compatibility_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-schema-compatibility-profile-v1",
        "sampled_payload_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_schema_compatibility_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_schema_compatibility_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, site_crawler_id=41, generated_run_id=30)


def test_list_generated_site_crawler_payload_schema_compatibility_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_schema_compatibility_profile",
        side_effect=ValueError("generated_run_id must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_schema_compatibility_profile(
                limit=20,
                generated_run_id=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "generated_run_id must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_lsh_candidate_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-lsh-candidate-profile-v1",
        "sampled_band_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_lsh_candidate_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_lsh_candidate_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, site_crawler_id=41, generated_run_id=30)


def test_list_generated_site_crawler_payload_lsh_candidate_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_lsh_candidate_profile",
        side_effect=ValueError("site_crawler_id must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_lsh_candidate_profile(
                limit=20,
                site_crawler_id=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "site_crawler_id must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_lsh_similarity_verification_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-lsh-similarity-verification-profile-v1",
        "verified_candidate_pair_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_lsh_similarity_verification_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_lsh_similarity_verification_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            max_payload_bytes=4096,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        max_payload_bytes=4096,
    )


def test_list_generated_site_crawler_payload_lsh_similarity_verification_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_lsh_similarity_verification_profile",
        side_effect=ValueError("max_payload_bytes must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_lsh_similarity_verification_profile(
                limit=20,
                max_payload_bytes=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_payload_bytes must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_record_generated_site_crawler_payload_lsh_similarity_verifications_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-lsh-similarity-verification-ledger-v1",
        "recorded_verification_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_payload_lsh_similarity_verifications",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_site_crawler_payload_lsh_similarity_verifications(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            max_payload_bytes=4096,
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        max_payload_bytes=4096,
    )


def test_record_generated_site_crawler_payload_lsh_similarity_verifications_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_payload_lsh_similarity_verifications",
        side_effect=ValueError("max_payload_bytes must be a positive integer"),
    ):
        try:
            routes_generated_scripts.record_generated_site_crawler_payload_lsh_similarity_verifications(
                limit=20,
                max_payload_bytes=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_payload_bytes must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_similarity_storage_gate_preview_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-similarity-storage-gate-preview-v1",
        "would_skip_payload_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_similarity_storage_gate_preview",
        return_value=expected,
    ) as mock_preview:
        result = routes_generated_scripts.list_generated_site_crawler_payload_similarity_storage_gate_preview(
            limit=25,
            site_crawler_id=41,
            min_similarity_score=0.95,
            db=db,
        )

    assert result == expected
    mock_preview.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        min_similarity_score=0.95,
    )


def test_list_generated_site_crawler_payload_similarity_storage_gate_preview_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_similarity_storage_gate_preview",
        side_effect=ValueError("min_similarity_score must be a number between 0 and 1"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_similarity_storage_gate_preview(
                limit=20,
                min_similarity_score=1.5,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_similarity_score must be a number between 0 and 1"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_field_similarity_candidate_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-field-similarity-candidate-profile-v1",
        "candidate_pair_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_field_similarity_candidate_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_field_similarity_candidate_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, site_crawler_id=41, generated_run_id=30)


def test_list_generated_site_crawler_payload_field_similarity_candidate_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_field_similarity_candidate_profile",
        side_effect=ValueError("generated_run_id must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_field_similarity_candidate_profile(
                limit=20,
                generated_run_id=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "generated_run_id must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_field_similarity_storage_gate_preview_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-field-similarity-storage-gate-preview-v1",
        "would_skip_payload_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_field_similarity_storage_gate_preview",
        return_value=expected,
    ) as mock_preview:
        result = routes_generated_scripts.list_generated_site_crawler_payload_field_similarity_storage_gate_preview(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            min_shared_field_digest_count=3,
            include_cross_crawler=True,
            db=db,
        )

    assert result == expected
    mock_preview.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_shared_field_digest_count=3,
        include_cross_crawler=True,
    )


def test_list_generated_site_crawler_payload_field_similarity_storage_gate_preview_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_field_similarity_storage_gate_preview",
        side_effect=ValueError("min_shared_field_digest_count must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_field_similarity_storage_gate_preview(
                limit=20,
                min_shared_field_digest_count=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_shared_field_digest_count must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_quality_trend_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-trend-profile-v1",
        "sampled_payload_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_trend_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_trend_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, site_crawler_id=41, generated_run_id=30)


def test_list_generated_site_crawler_payload_quality_trend_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_trend_profile",
        side_effect=ValueError("site_crawler_id must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_quality_trend_profile(
                limit=20,
                site_crawler_id=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "site_crawler_id must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_quality_alert_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-alert-profile-v1",
        "alert_status": "warning",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_alert_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_alert_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            min_payload_count=5,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_payload_count=5,
    )


def test_list_generated_site_crawler_payload_quality_alert_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_alert_profile",
        side_effect=ValueError("min_payload_count must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_quality_alert_profile(
                limit=20,
                site_crawler_id=41,
                min_payload_count=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_payload_count must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_quality_runbook_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-runbook-profile-v1",
        "runbook_status": "warning",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_runbook_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_runbook_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            min_payload_count=5,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_payload_count=5,
    )


def test_list_generated_site_crawler_payload_quality_runbook_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_runbook_profile",
        side_effect=ValueError("min_payload_count must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_quality_runbook_profile(
                limit=20,
                site_crawler_id=41,
                min_payload_count=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_payload_count must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_quality_prometheus_metrics_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-prometheus-metrics-v1",
        "metrics_text": "webarchiver_generated_site_crawler_payload_quality_runbook_status 2\n",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_prometheus_metrics",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_prometheus_metrics(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            min_payload_count=5,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_payload_count=5,
    )


def test_list_generated_site_crawler_payload_quality_prometheus_metrics_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_prometheus_metrics",
        side_effect=ValueError("min_payload_count must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_quality_prometheus_metrics(
                limit=20,
                site_crawler_id=41,
                min_payload_count=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_payload_count must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_payload_quality_prometheus_alert_rules_route_delegates() -> None:
    expected = {
        "profile": "generated-site-crawler-payload-quality-prometheus-alert-rules-v1",
        "rules_text": "groups: []\n",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_prometheus_alert_rules",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_prometheus_alert_rules()

    assert result == expected
    mock_profile.assert_called_once_with()


def test_list_generated_site_crawler_payload_quality_webhook_payload_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-webhook-payload-v1",
        "delivery_recommended": True,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_webhook_payload_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_webhook_payload_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            min_payload_count=5,
            min_status="critical",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_payload_count=5,
        min_status="critical",
    )


def test_list_generated_site_crawler_payload_quality_webhook_payload_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_webhook_payload_profile",
        side_effect=ValueError("min_payload_count must be a positive integer"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_quality_webhook_payload_profile(
                limit=20,
                site_crawler_id=41,
                min_payload_count=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_payload_count must be a positive integer"
        else:
            raise AssertionError("expected 400")


def test_enqueue_generated_site_crawler_payload_quality_alert_notification_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-enqueue-v1",
        "enqueue_result": "enqueued",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.enqueue_payload_quality_alert_notification",
        return_value=expected,
    ) as mock_enqueue:
        result = routes_generated_scripts.enqueue_generated_site_crawler_payload_quality_alert_notification(
            {
                "target_key": "ops-primary",
                "target_endpoint_hash_prefix": "a" * 16,
                "limit": 25,
                "site_crawler_id": 41,
                "generated_run_id": 30,
                "min_payload_count": 5,
                "min_status": "critical",
                "max_attempts": 4,
            },
            db=db,
        )

    assert result == expected
    mock_enqueue.assert_called_once_with(
        db,
        target_key="ops-primary",
        target_endpoint_hash_prefix="a" * 16,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_payload_count=5,
        min_status="critical",
        max_attempts=4,
    )


def test_list_generated_site_crawler_payload_quality_alert_notification_queue_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-queue-profile-v1",
        "notification_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_alert_notification_queue_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_alert_notification_queue_profile(
            limit=25,
            target_key="ops-primary",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, target_key="ops-primary")


def test_list_generated_site_crawler_payload_quality_alert_notification_queue_alert_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-queue-alert-profile-v1",
        "alert_status": "warning",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_alert_notification_queue_alert_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_quality_alert_notification_queue_alert_profile(
            limit=25,
            target_key="ops-primary",
            pending_due_warning_threshold=2,
            pending_due_critical_threshold=20,
            oldest_due_age_warning_seconds=60,
            oldest_due_age_critical_seconds=600,
            retry_pending_warning_threshold=3,
            retry_pending_critical_threshold=30,
            claimed_expired_warning_threshold=4,
            claimed_expired_critical_threshold=40,
            failed_warning_threshold=5,
            failed_critical_threshold=50,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        target_key="ops-primary",
        pending_due_warning_threshold=2,
        pending_due_critical_threshold=20,
        oldest_due_age_warning_seconds=60,
        oldest_due_age_critical_seconds=600,
        retry_pending_warning_threshold=3,
        retry_pending_critical_threshold=30,
        claimed_expired_warning_threshold=4,
        claimed_expired_critical_threshold=40,
        failed_warning_threshold=5,
        failed_critical_threshold=50,
    )


def test_list_generated_site_crawler_payload_quality_alert_notification_queue_alert_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_quality_alert_notification_queue_alert_profile",
        side_effect=ValueError("pending_due_warning_threshold must be <= pending_due_critical_threshold"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_quality_alert_notification_queue_alert_profile(
                limit=25,
                db=db,
            )
        except routes_generated_scripts.HTTPException as exc:
            assert exc.status_code == 400
            assert "pending_due_warning_threshold" in str(exc.detail)
        else:
            raise AssertionError("expected HTTPException")


def test_claim_next_generated_site_crawler_payload_quality_alert_notification_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-claim-next-v1",
        "claim_next_result": "claimed",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.claim_next_payload_quality_alert_notification",
        return_value=expected,
    ) as mock_claim:
        result = routes_generated_scripts.claim_next_generated_site_crawler_payload_quality_alert_notification(
            {
                "worker_id": "payload-quality-notifier-a",
                "target_key": "ops-primary",
                "visibility_timeout_seconds": 120,
            },
            db=db,
        )

    assert result == expected
    mock_claim.assert_called_once_with(
        db,
        worker_id="payload-quality-notifier-a",
        target_key="ops-primary",
        visibility_timeout_seconds=120,
    )


def test_reclaim_expired_generated_site_crawler_payload_quality_alert_notification_claims_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-expired-claim-reclaim-v1",
        "reclaimed_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.reclaim_expired_payload_quality_alert_notification_claims",
        return_value=expected,
    ) as mock_reclaim:
        result = routes_generated_scripts.reclaim_expired_generated_site_crawler_payload_quality_alert_notification_claims(
            {
                "limit": 25,
                "retry_delay_seconds": 120,
            },
            db=db,
        )

    assert result == expected
    mock_reclaim.assert_called_once_with(
        db,
        limit=25,
        retry_delay_seconds=120,
    )


def test_record_generated_site_crawler_payload_quality_alert_notification_delivery_result_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-quality-alert-notification-delivery-record-v1",
        "delivery_result": "sent",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_payload_quality_alert_notification_delivery_result",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_site_crawler_payload_quality_alert_notification_delivery_result(
            701,
            {
                "delivery_result": "sent",
                "http_status": 202,
                "error_kind": "none",
                "retry_delay_seconds": 120,
                "worker_id": "payload-quality-notifier-a",
                "claim_token": "claim-token",
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        notification_id=701,
        delivery_result="sent",
        http_status=202,
        error_kind="none",
        retry_delay_seconds=120,
        worker_id="payload-quality-notifier-a",
        claim_token="claim-token",
    )


def test_list_generated_site_crawler_payload_selector_drift_repair_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-payload-selector-drift-repair-profile-v1",
        "drift_status": "selector_repair_review_recommended",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_selector_drift_repair_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_payload_selector_drift_repair_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            min_payload_count=5,
            field_missing_rate_threshold=0.75,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_payload_count=5,
        field_missing_rate_threshold=0.75,
    )


def test_list_generated_site_crawler_payload_selector_drift_repair_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_selector_drift_repair_profile",
        side_effect=ValueError("field_missing_rate_threshold must be a number between 0 and 1"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_payload_selector_drift_repair_profile(
                limit=20,
                site_crawler_id=41,
                field_missing_rate_threshold=2,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "field_missing_rate_threshold must be a number between 0 and 1"
        else:
            raise AssertionError("expected 400")


def test_list_generated_site_crawler_selector_repair_policy_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-repair-policy-profile-v1",
        "current_policy_decision": {"decision": "repair_request_allowed_trial_required"},
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_repair_policy_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_site_crawler_selector_repair_policy_profile(
            limit=25,
            site_crawler_id=41,
            generated_run_id=30,
            min_payload_count=5,
            field_missing_rate_threshold=0.75,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        site_crawler_id=41,
        generated_run_id=30,
        min_payload_count=5,
        field_missing_rate_threshold=0.75,
    )


def test_list_generated_site_crawler_selector_repair_policy_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_repair_policy_profile",
        side_effect=ValueError("field_missing_rate_threshold must be a number between 0 and 1"),
    ):
        try:
            routes_generated_scripts.list_generated_site_crawler_selector_repair_policy_profile(
                limit=20,
                site_crawler_id=41,
                field_missing_rate_threshold=2,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "field_missing_rate_threshold must be a number between 0 and 1"
        else:
            raise AssertionError("expected 400")


def test_enqueue_generated_site_crawler_selector_drift_repair_requests_route_delegates_body() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-repair-request-enqueue-v1",
        "inserted_request_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.enqueue_selector_drift_repair_requests",
        return_value=expected,
    ) as mock_enqueue:
        result = routes_generated_scripts.enqueue_generated_site_crawler_selector_drift_repair_requests(
            41,
            {
                "limit": 25,
                "generated_run_id": 30,
                "min_payload_count": 5,
                "field_missing_rate_threshold": 0.75,
            },
            db=db,
        )

    assert result == expected
    mock_enqueue.assert_called_once_with(
        db,
        site_crawler_id=41,
        limit=25,
        generated_run_id=30,
        min_payload_count=5,
        field_missing_rate_threshold=0.75,
    )


def test_enqueue_generated_site_crawler_selector_drift_repair_requests_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.enqueue_selector_drift_repair_requests",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.enqueue_generated_site_crawler_selector_drift_repair_requests(404, {}, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_process_claimed_generated_site_crawler_selector_drift_repair_request_route_delegates_token_guard() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-repair-request-process-claimed-v1",
        "process_result": "completed_plan_only",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.process_claimed_selector_drift_repair_request",
        return_value=expected,
    ) as mock_process:
        result = routes_generated_scripts.process_claimed_generated_site_crawler_selector_drift_repair_request(
            751,
            {"worker_id": "repair-worker-a", "claim_token": "claim-token"},
            db=db,
        )

    assert result == expected
    mock_process.assert_called_once_with(
        db,
        request_id=751,
        worker_id="repair-worker-a",
        claim_token="claim-token",
    )


def test_process_claimed_generated_site_crawler_selector_drift_repair_request_route_maps_validation_to_400() -> None:
    db = MagicMock()

    try:
        routes_generated_scripts.process_claimed_generated_site_crawler_selector_drift_repair_request(
            751,
            {"worker_id": "repair-worker-a"},
            db=db,
        )
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "claim_token is required"
    else:
        raise AssertionError("expected 400")


def test_get_generated_site_crawler_selector_drift_repair_trial_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-repair-trial-profile-v1",
        "trial_status": "selector_trial_failed",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_drift_repair_trial_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.get_generated_site_crawler_selector_drift_repair_trial_profile(
            753,
            limit=25,
            min_selector_success_rate=0.75,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        request_id=753,
        limit=25,
        min_selector_success_rate=0.75,
    )


def test_get_generated_site_crawler_selector_drift_repair_trial_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_drift_repair_trial_profile",
        side_effect=ValueError("min_selector_success_rate must be a number between 0 and 1"),
    ):
        try:
            routes_generated_scripts.get_generated_site_crawler_selector_drift_repair_trial_profile(
                753,
                limit=20,
                min_selector_success_rate=2,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_selector_success_rate must be a number between 0 and 1"
        else:
            raise AssertionError("expected 400")


def test_get_generated_site_crawler_selector_drift_candidate_selector_trial_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-candidate-selector-trial-profile-v1",
        "trial_status": "candidate_selector_trial_passed",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_drift_candidate_selector_trial_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.get_generated_site_crawler_selector_drift_candidate_selector_trial_profile(
            754,
            limit=25,
            max_source_bytes=4096,
            max_candidate_selectors=6,
            min_candidate_success_rate=0.75,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        request_id=754,
        limit=25,
        max_source_bytes=4096,
        max_candidate_selectors=6,
        min_candidate_success_rate=0.75,
    )


def test_get_generated_site_crawler_selector_drift_candidate_selector_trial_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_drift_candidate_selector_trial_profile",
        side_effect=ValueError("max_candidate_selectors must be between 1 and 20"),
    ):
        try:
            routes_generated_scripts.get_generated_site_crawler_selector_drift_candidate_selector_trial_profile(
                754,
                max_candidate_selectors=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_candidate_selectors must be between 1 and 20"
        else:
            raise AssertionError("expected 400")


def test_record_generated_site_crawler_selector_drift_candidate_selector_trials_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-candidate-selector-trial-ledger-v1",
        "recorded_trial_count": 1,
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_candidate_selector_trials",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_site_crawler_selector_drift_candidate_selector_trials(
            755,
            limit=25,
            max_source_bytes=4096,
            max_candidate_selectors=6,
            min_candidate_success_rate=0.75,
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        request_id=755,
        limit=25,
        max_source_bytes=4096,
        max_candidate_selectors=6,
        min_candidate_success_rate=0.75,
    )


def test_record_generated_site_crawler_selector_drift_candidate_selector_trials_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_candidate_selector_trials",
        side_effect=ValueError("max_candidate_selectors must be between 1 and 20"),
    ):
        try:
            routes_generated_scripts.record_generated_site_crawler_selector_drift_candidate_selector_trials(
                755,
                max_candidate_selectors=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "max_candidate_selectors must be between 1 and 20"
        else:
            raise AssertionError("expected 400")


def test_approve_generated_site_crawler_selector_repair_trial_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-candidate-selector-trial-approval-v1",
        "approval_status": "approved_for_selector_update_proposal",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.approve_selector_drift_candidate_selector_trial",
        return_value=expected,
    ) as mock_approve:
        result = routes_generated_scripts.approve_generated_site_crawler_selector_repair_trial(
            901,
            {
                "decision": "approve",
                "reviewer_id": "selector-reviewer@example.test",
                "review_note": "safe to propose",
            },
            db=db,
        )

    assert result == expected
    mock_approve.assert_called_once_with(
        db,
        trial_id=901,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
        review_note="safe to propose",
    )


def test_approve_generated_site_crawler_selector_repair_trial_route_maps_validation_to_400() -> None:
    db = MagicMock()

    try:
        routes_generated_scripts.approve_generated_site_crawler_selector_repair_trial(
            901,
            {"reviewer_id": "selector-reviewer@example.test"},
            db=db,
        )
    except Exception as exc:
        assert getattr(exc, "status_code") == 400
        assert getattr(exc, "detail") == "decision is required"
    else:
        raise AssertionError("expected 400")


def test_approve_generated_site_crawler_selector_repair_trial_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.approve_selector_drift_candidate_selector_trial",
        side_effect=LookupError("selector repair trial not found"),
    ):
        try:
            routes_generated_scripts.approve_generated_site_crawler_selector_repair_trial(
                999,
                {"decision": "approve", "reviewer_id": "selector-reviewer@example.test"},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector repair trial not found"
        else:
            raise AssertionError("expected 404")


def test_record_generated_site_crawler_selector_update_proposal_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-update-proposal-v1",
        "proposal_status": "pending_selector_materialization",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_selector_update_proposal",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_site_crawler_selector_update_proposal(
            950,
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(db, approval_id=950)


def test_record_generated_site_crawler_selector_update_proposal_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_selector_update_proposal",
        side_effect=LookupError("selector repair approval not found"),
    ):
        try:
            routes_generated_scripts.record_generated_site_crawler_selector_update_proposal(999, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector repair approval not found"
        else:
            raise AssertionError("expected 404")


def test_record_generated_site_crawler_selector_materialization_request_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-materialization-request-v1",
        "materialization_status": "pending",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_selector_materialization_request",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_site_crawler_selector_materialization_request(
            980,
            {"materialization_kind": "manual_selector_materialization"},
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        proposal_id=980,
        materialization_kind="manual_selector_materialization",
    )


def test_record_generated_site_crawler_selector_materialization_request_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_selector_materialization_request",
        side_effect=LookupError("selector update proposal not found"),
    ):
        try:
            routes_generated_scripts.record_generated_site_crawler_selector_materialization_request(999, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector update proposal not found"
        else:
            raise AssertionError("expected 404")


def test_process_generated_site_crawler_selector_materialization_request_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-materialization-plan-v1",
        "materialization_status": "materialization_plan_recorded",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.process_selector_drift_selector_materialization_request",
        return_value=expected,
    ) as mock_process:
        result = routes_generated_scripts.process_generated_site_crawler_selector_materialization_request(990, db=db)

    assert result == expected
    mock_process.assert_called_once_with(db, materialization_request_id=990)


def test_process_generated_site_crawler_selector_materialization_request_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.process_selector_drift_selector_materialization_request",
        side_effect=LookupError("selector materialization request not found"),
    ):
        try:
            routes_generated_scripts.process_generated_site_crawler_selector_materialization_request(999, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector materialization request not found"
        else:
            raise AssertionError("expected 404")


def test_materialize_generated_site_crawler_selector_deterministic_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-materialization-patch-artifact-v1",
        "materialization_status": "selector_patch_artifact_materialized",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.materialize_selector_drift_deterministic_patch_artifact",
        return_value=expected,
    ) as mock_materialize:
        result = routes_generated_scripts.materialize_generated_site_crawler_selector_deterministic_patch_artifact(
            990,
            {"limit": 25, "max_source_bytes": 4096, "max_candidate_selectors": 6},
            db=db,
        )

    assert result == expected
    mock_materialize.assert_called_once_with(
        db,
        materialization_request_id=990,
        limit=25,
        max_source_bytes=4096,
        max_candidate_selectors=6,
    )


def test_materialize_generated_site_crawler_selector_deterministic_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.materialize_selector_drift_deterministic_patch_artifact",
        side_effect=LookupError("selector materialization request not found"),
    ):
        try:
            routes_generated_scripts.materialize_generated_site_crawler_selector_deterministic_patch_artifact(
                999,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector materialization request not found"
        else:
            raise AssertionError("expected 404")


def test_record_generated_site_crawler_selector_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-artifact-v1",
        "patch_status": "selector_patch_artifact_recorded",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_selector_patch_artifact",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_site_crawler_selector_patch_artifact(
            992,
            {
                "patch_storage_key": "selector-patches/crawler-41/request-992/patch.json",
                "patch_digest": "sha256:" + ("a" * 64),
                "patch_size_bytes": 512,
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        materialization_request_id=992,
        patch_storage_key="selector-patches/crawler-41/request-992/patch.json",
        patch_digest="sha256:" + ("a" * 64),
        patch_size_bytes=512,
        patch_content_type="application/json",
        patch_schema_version="generated-site-crawler-selector-patch-v1",
    )


def test_record_generated_site_crawler_selector_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.record_selector_drift_selector_patch_artifact",
        side_effect=LookupError("selector materialization request not found"),
    ):
        try:
            routes_generated_scripts.record_generated_site_crawler_selector_patch_artifact(
                999,
                {
                    "patch_storage_key": "selector-patches/missing/patch.json",
                    "patch_digest": "sha256:" + ("b" * 64),
                    "patch_size_bytes": 128,
                },
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector materialization request not found"
        else:
            raise AssertionError("expected 404")


def test_verify_generated_site_crawler_selector_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-artifact-verification-v1",
        "verification_status": "verified_selector_patch_artifact",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.verify_selector_drift_selector_patch_artifact",
        return_value=expected,
    ) as mock_verify:
        result = routes_generated_scripts.verify_generated_site_crawler_selector_patch_artifact(
            994,
            {"max_patch_bytes": 4096},
            db=db,
        )

    assert result == expected
    mock_verify.assert_called_once_with(db, patch_artifact_id=994, max_patch_bytes=4096)


def test_verify_generated_site_crawler_selector_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.verify_selector_drift_selector_patch_artifact",
        side_effect=LookupError("selector patch artifact not found"),
    ):
        try:
            routes_generated_scripts.verify_generated_site_crawler_selector_patch_artifact(999, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector patch artifact not found"
        else:
            raise AssertionError("expected 404")


def test_apply_generated_site_crawler_selector_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-apply-v1",
        "application_status": "applied_selector_patch_to_crawler_schema",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.apply_selector_drift_selector_patch_artifact",
        return_value=expected,
    ) as mock_apply:
        result = routes_generated_scripts.apply_generated_site_crawler_selector_patch_artifact(
            996,
            {"max_patch_bytes": 4096},
            db=db,
        )

    assert result == expected
    mock_apply.assert_called_once_with(db, patch_artifact_id=996, max_patch_bytes=4096)


def test_apply_generated_site_crawler_selector_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.apply_selector_drift_selector_patch_artifact",
        side_effect=LookupError("selector patch artifact not found"),
    ):
        try:
            routes_generated_scripts.apply_generated_site_crawler_selector_patch_artifact(999, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector patch artifact not found"
        else:
            raise AssertionError("expected 404")


def test_post_apply_trial_generated_site_crawler_selector_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-post-apply-trial-v1",
        "post_apply_trial_status": "post_apply_schema_trial_passed",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.post_apply_trial_selector_drift_selector_patch_artifact",
        return_value=expected,
    ) as mock_trial:
        result = routes_generated_scripts.post_apply_trial_generated_site_crawler_selector_patch_artifact(
            998,
            {"max_patch_bytes": 4096},
            db=db,
        )

    assert result == expected
    mock_trial.assert_called_once_with(db, patch_artifact_id=998, max_patch_bytes=4096)


def test_post_apply_trial_generated_site_crawler_selector_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.post_apply_trial_selector_drift_selector_patch_artifact",
        side_effect=LookupError("selector patch artifact not found"),
    ):
        try:
            routes_generated_scripts.post_apply_trial_generated_site_crawler_selector_patch_artifact(999, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector patch artifact not found"
        else:
            raise AssertionError("expected 404")


def test_post_apply_source_trial_generated_site_crawler_selector_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-post-apply-source-trial-v1",
        "post_apply_source_trial_status": "post_apply_source_dom_trial_passed",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.post_apply_source_trial_selector_drift_selector_patch_artifact",
        return_value=expected,
    ) as mock_trial:
        result = routes_generated_scripts.post_apply_source_trial_generated_site_crawler_selector_patch_artifact(
            998,
            {
                "limit": 5,
                "max_source_bytes": 4096,
                "max_patch_bytes": 2048,
                "min_success_rate": 0.75,
            },
            db=db,
        )

    assert result == expected
    mock_trial.assert_called_once_with(
        db,
        patch_artifact_id=998,
        limit=5,
        max_source_bytes=4096,
        max_patch_bytes=2048,
        min_success_rate=0.75,
    )


def test_post_apply_source_trial_generated_site_crawler_selector_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.post_apply_source_trial_selector_drift_selector_patch_artifact",
        side_effect=LookupError("selector patch artifact not found"),
    ):
        try:
            routes_generated_scripts.post_apply_source_trial_generated_site_crawler_selector_patch_artifact(999, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector patch artifact not found"
        else:
            raise AssertionError("expected 404")


def test_post_apply_live_payload_trial_generated_site_crawler_selector_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-post-apply-live-payload-trial-v1",
        "post_apply_live_trial_status": "post_apply_live_payload_trial_passed",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact",
        return_value=expected,
    ) as mock_trial:
        result = routes_generated_scripts.post_apply_live_payload_trial_generated_site_crawler_selector_patch_artifact(
            998,
            {
                "limit": 5,
                "max_source_bytes": 4096,
                "max_text_chars": 2048,
                "min_field_coverage_ratio": 0.75,
            },
            db=db,
        )

    assert result == expected
    mock_trial.assert_called_once_with(
        db,
        patch_artifact_id=998,
        limit=5,
        max_source_bytes=4096,
        max_text_chars=2048,
        min_field_coverage_ratio=0.75,
    )


def test_post_apply_live_payload_trial_generated_site_crawler_selector_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.post_apply_live_payload_trial_selector_drift_selector_patch_artifact",
        side_effect=LookupError("selector patch artifact not found"),
    ):
        try:
            routes_generated_scripts.post_apply_live_payload_trial_generated_site_crawler_selector_patch_artifact(
                999,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector patch artifact not found"
        else:
            raise AssertionError("expected 404")


def test_review_generated_site_crawler_selector_patch_artifact_promotion_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-promotion-review-v1",
        "promotion_status": "approved_for_selector_patch_promotion",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.review_selector_drift_selector_patch_promotion",
        return_value=expected,
    ) as mock_review:
        result = routes_generated_scripts.review_generated_site_crawler_selector_patch_artifact_promotion(
            998,
            {
                "decision": "approve",
                "reviewer_id": "selector-reviewer@example.test",
                "review_note": "promote after dry run",
            },
            db=db,
        )

    assert result == expected
    mock_review.assert_called_once_with(
        db,
        patch_artifact_id=998,
        decision="approve",
        reviewer_id="selector-reviewer@example.test",
        review_note="promote after dry run",
    )


def test_review_generated_site_crawler_selector_patch_artifact_promotion_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.review_selector_drift_selector_patch_promotion",
        side_effect=LookupError("selector patch artifact not found"),
    ):
        try:
            routes_generated_scripts.review_generated_site_crawler_selector_patch_artifact_promotion(
                999,
                {"decision": "approve", "reviewer_id": "selector-reviewer@example.test"},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector patch artifact not found"
        else:
            raise AssertionError("expected 404")


def test_rollback_generated_site_crawler_selector_patch_artifact_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-rollback-v1",
        "rollback_status": "rolled_back_selector_patch",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.rollback_selector_drift_selector_patch_artifact",
        return_value=expected,
    ) as mock_rollback:
        result = routes_generated_scripts.rollback_generated_site_crawler_selector_patch_artifact(
            1006,
            {
                "reviewer_id": "selector-reviewer@example.test",
                "rollback_reason": "post promotion regression",
            },
            db=db,
        )

    assert result == expected
    mock_rollback.assert_called_once_with(
        db,
        patch_artifact_id=1006,
        reviewer_id="selector-reviewer@example.test",
        rollback_reason="post promotion regression",
    )


def test_rollback_generated_site_crawler_selector_patch_artifact_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.rollback_selector_drift_selector_patch_artifact",
        side_effect=LookupError("selector patch artifact not found"),
    ):
        try:
            routes_generated_scripts.rollback_generated_site_crawler_selector_patch_artifact(
                999,
                {"reviewer_id": "selector-reviewer@example.test"},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "selector patch artifact not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_health_rollback_controller_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-health-rollback-controller-v1",
        "controller_decision": "rollback_applied",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_health_rollback_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_generated_site_crawler_selector_patch_health_rollback_controller(
            41,
            {
                "apply": True,
                "limit": 25,
                "min_payload_count": 5,
                "generated_run_id": 30,
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once_with(
        db,
        crawler_id=41,
        apply=True,
        limit=25,
        min_payload_count=5,
        generated_run_id=30,
    )


def test_selector_patch_health_rollback_controller_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_health_rollback_controller",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.run_generated_site_crawler_selector_patch_health_rollback_controller(
                999,
                {"apply": False},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_holdout_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-holdout-profile-v1",
        "holdout_status": "holdout_ready_for_promotion_review",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_holdout_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.get_generated_site_crawler_selector_patch_holdout_profile(
            41,
            limit=25,
            min_holdout_payload_count=5,
            max_rejected_payload_rate=0.1,
            generated_run_id=30,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        crawler_id=41,
        limit=25,
        min_holdout_payload_count=5,
        max_rejected_payload_rate=0.1,
        generated_run_id=30,
    )


def test_selector_patch_holdout_profile_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_holdout_profile",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.get_generated_site_crawler_selector_patch_holdout_profile(
                999,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_auto_promotion_controller_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-auto-promotion-controller-v1",
        "controller_decision": "promotion_applied",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_auto_promotion_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_generated_site_crawler_selector_patch_auto_promotion_controller(
            41,
            {
                "apply": True,
                "limit": 25,
                "min_holdout_payload_count": 5,
                "max_rejected_payload_rate": 0.1,
                "generated_run_id": 30,
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once_with(
        db,
        crawler_id=41,
        apply=True,
        limit=25,
        min_holdout_payload_count=5,
        max_rejected_payload_rate=0.1,
        generated_run_id=30,
    )


def test_selector_patch_auto_promotion_controller_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_auto_promotion_controller",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.run_generated_site_crawler_selector_patch_auto_promotion_controller(
                999,
                {"apply": False},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_registry_promotion_controller_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-registry-promotion-controller-v1",
        "controller_decision": "registry_promotion_applied",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_registry_promotion_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_generated_site_crawler_selector_patch_registry_promotion_controller(
            41,
            {
                "apply": True,
                "patch_artifact_id": 1013,
                "limit": 25,
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once_with(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1013,
        limit=25,
    )


def test_selector_patch_registry_promotion_controller_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_registry_promotion_controller",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.run_generated_site_crawler_selector_patch_registry_promotion_controller(
                999,
                {"apply": False},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_script_registry_activation_controller_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-script-registry-activation-controller-v1",
        "controller_decision": "script_registry_activation_applied",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_script_registry_activation_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_generated_site_crawler_selector_patch_script_registry_activation_controller(
            41,
            {
                "apply": True,
                "patch_artifact_id": 1013,
                "limit": 25,
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once_with(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1013,
        limit=25,
    )


def test_selector_patch_script_registry_activation_controller_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_script_registry_activation_controller",
        side_effect=LookupError("crawler script not found"),
    ):
        try:
            routes_generated_scripts.run_generated_site_crawler_selector_patch_script_registry_activation_controller(
                999,
                {"apply": False},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "crawler script not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_deployment_rollout_controller_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-deployment-rollout-controller-v1",
        "controller_decision": "deployment_rollout_applied",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_deployment_rollout_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_generated_site_crawler_selector_patch_deployment_rollout_controller(
            41,
            {
                "apply": True,
                "patch_artifact_id": 1013,
                "limit": 25,
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once_with(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1013,
        limit=25,
    )


def test_selector_patch_deployment_rollout_controller_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_deployment_rollout_controller",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.run_generated_site_crawler_selector_patch_deployment_rollout_controller(
                999,
                {"apply": False},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_schedule_activation_controller_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-schedule-activation-controller-v1",
        "controller_decision": "schedule_activation_applied",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_schedule_activation_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_generated_site_crawler_selector_patch_schedule_activation_controller(
            41,
            {
                "apply": True,
                "patch_artifact_id": 1013,
                "limit": 25,
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once_with(
        db,
        crawler_id=41,
        apply=True,
        patch_artifact_id=1013,
        limit=25,
    )


def test_selector_patch_schedule_activation_controller_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_schedule_activation_controller",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.run_generated_site_crawler_selector_patch_schedule_activation_controller(
                999,
                {"apply": False},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_selector_patch_schedule_request_enqueue_controller_route_delegates() -> None:
    db = MagicMock()
    expected = {
        "profile": "generated-site-crawler-selector-drift-selector-patch-schedule-request-enqueue-controller-v1",
        "controller_decision": "schedule_request_enqueued",
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_schedule_request_enqueue_controller",
        return_value=expected,
    ) as mock_controller:
        result = routes_generated_scripts.run_generated_site_crawler_selector_patch_schedule_request_enqueue_controller(
            41,
            {
                "apply": True,
                "patch_artifact_id": 1013,
                "limit": 25,
                "now": "2026-05-23T11:00:00+00:00",
            },
            db=db,
        )

    assert result == expected
    mock_controller.assert_called_once()
    _, kwargs = mock_controller.call_args
    assert kwargs["crawler_id"] == 41
    assert kwargs["apply"] is True
    assert kwargs["patch_artifact_id"] == 1013
    assert kwargs["limit"] == 25
    assert kwargs["now"].isoformat() == "2026-05-23T11:00:00+00:00"


def test_selector_patch_schedule_request_enqueue_controller_route_maps_missing_to_404() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.selector_patch_schedule_request_enqueue_controller",
        side_effect=LookupError("generated site crawler not found"),
    ):
        try:
            routes_generated_scripts.run_generated_site_crawler_selector_patch_schedule_request_enqueue_controller(
                999,
                {"apply": False},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_get_generated_site_crawler_route_returns_404_for_missing_registry_row() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.site_crawler_service.get_site_crawler", return_value=None):
        try:
            routes_generated_scripts.get_generated_site_crawler(404, db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "generated site crawler not found"
        else:
            raise AssertionError("expected 404")


def test_review_generated_site_crawler_route_delegates_review_gate() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-registry-v1", "review_status": "approved"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.review_site_crawler",
        return_value=expected,
    ) as mock_review:
        result = routes_generated_scripts.review_generated_site_crawler(
            9,
            {
                "review_status": "approved",
                "reviewer": "alice",
                "review_note": "ok",
                "status": "active",
                "schedule_status": "active",
                "deployment_status": "deployed",
            },
            db,
        )

    assert result == expected
    mock_review.assert_called_once_with(
        db,
        crawler_id=9,
        review_status="approved",
        reviewer="alice",
        review_note="ok",
        status="active",
        schedule_status="active",
        deployment_status="deployed",
    )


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


def test_generated_crawler_learning_sample_manifest_profile_route_uses_bounded_limit() -> None:
    db = MagicMock()
    expected = {"profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_sample_manifest_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_sample_manifest_profile(limit=25, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25)


def test_generated_crawler_learning_sample_label_record_route_delegates_sanitized_payload() -> None:
    db = MagicMock()
    expected = {"profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-label-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_learning_sample_label",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_crawler_learning_sample_label(
            {
                "sample_key_hash_prefix": "8d505c611994b94e",
                "script_id": 41,
                "run_id": 901,
                "split": "holdout",
                "label_kind": "usefulness",
                "label_value": "useful",
                "confidence_bucket": "high",
                "reviewer_id": "reviewer@example.com",
                "label_metadata": {"label_reason": "passed", "raw_url": "ignored"},
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        sample_key_hash_prefix="8d505c611994b94e",
        evidence_schema_version="generated-learning-export-row-v1",
        split="holdout",
        label_kind="usefulness",
        label_value="useful",
        source="manual_review",
        script_id=41,
        run_id=901,
        label_status="recorded",
        confidence_bucket="high",
        reviewer_id="reviewer@example.com",
        label_metadata={"label_reason": "passed", "raw_url": "ignored"},
    )


def test_generated_crawler_learning_sample_label_record_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_learning_sample_label",
        side_effect=ValueError("split must be one of holdout, train"),
    ):
        try:
            routes_generated_scripts.record_generated_crawler_learning_sample_label(
                {
                    "sample_key_hash_prefix": "8d505c611994b94e",
                    "split": "bad",
                    "label_kind": "usefulness",
                    "label_value": "useful",
                },
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "split must be one of holdout, train"
        else:
            raise AssertionError("expected 400")


def test_generated_crawler_learning_sample_label_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {"profile": "label-studio-mlflow-delta-inspired-generated-learning-sample-label-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_sample_label_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_sample_label_profile(
            limit=25,
            split="holdout",
            label_kind="usefulness",
            label_status="recorded",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        split="holdout",
        label_kind="usefulness",
        label_status="recorded",
    )


def test_generated_crawler_learning_holdout_label_readiness_profile_route_delegates_inputs() -> None:
    db = MagicMock()
    expected = {"profile": "label-studio-mlflow-inspired-generated-learning-holdout-label-readiness-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_holdout_label_readiness_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_holdout_label_readiness_profile(
            limit=25,
            min_label_coverage_ratio=0.75,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, min_label_coverage_ratio=0.75)


def test_generated_crawler_learning_holdout_label_readiness_profile_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_holdout_label_readiness_profile",
        side_effect=ValueError("min_label_coverage_ratio must be a number between 0 and 1"),
    ):
        try:
            routes_generated_scripts.list_generated_crawler_learning_holdout_label_readiness_profile(
                limit=25,
                min_label_coverage_ratio=2,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "min_label_coverage_ratio must be a number between 0 and 1"
        else:
            raise AssertionError("expected 400")


def test_generated_crawler_learning_label_studio_task_export_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {"profile": "label-studio-inspired-generated-learning-task-export-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_label_studio_task_export_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_label_studio_task_export_profile(
            limit=25,
            split="holdout",
            label_status="recorded",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        split="holdout",
        label_status="recorded",
    )


def test_generated_crawler_learning_holdout_dataset_package_profile_route_delegates_inputs() -> None:
    db = MagicMock()
    expected = {"profile": "mlflow-delta-inspired-generated-learning-holdout-dataset-package-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_holdout_dataset_package_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_holdout_dataset_package_profile(
            limit=25,
            min_label_coverage_ratio=0.75,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        min_label_coverage_ratio=0.75,
    )


def test_generated_crawler_learning_snapshot_manifest_record_route_delegates_sanitized_payload() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-inspired-generated-learning-snapshot-manifest-record-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_learning_snapshot_manifest",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_crawler_learning_snapshot_manifest(
            {
                "snapshot_id": "snapshot-20260525",
                "export_window": "window-20260525",
                "shard_id": 7,
                "manifest_digest_prefix": "a" * 16,
                "content_digest_prefix": "b" * 16,
                "input_profile_digest_prefix": "c" * 16,
                "source_run_watermark": 902,
                "source_label_watermark": 17,
                "row_count": 1000,
                "training_row_count": 800,
                "holdout_row_count": 200,
                "labeled_holdout_row_count": 160,
                "byte_count": 4096,
                "manifest_metadata": {"export_job_id": "job-20260525", "raw_url": "ignored"},
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        snapshot_id="snapshot-20260525",
        export_window="window-20260525",
        shard_id=7,
        evidence_schema_version="generated-learning-export-row-v1",
        producer_version="generated-learning-snapshot-manifest-ledger-v1",
        manifest_digest_prefix="a" * 16,
        source_run_watermark=902,
        source_label_watermark=17,
        row_count=1000,
        training_row_count=800,
        holdout_row_count=200,
        labeled_holdout_row_count=160,
        byte_count=4096,
        content_digest_prefix="b" * 16,
        input_profile_digest_prefix="c" * 16,
        manifest_status="recorded",
        manifest_metadata={"export_job_id": "job-20260525", "raw_url": "ignored"},
    )


def test_generated_crawler_learning_snapshot_manifest_record_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_learning_snapshot_manifest",
        side_effect=ValueError("manifest_digest_prefix must be a hex hash prefix"),
    ):
        try:
            routes_generated_scripts.record_generated_crawler_learning_snapshot_manifest(
                {
                    "snapshot_id": "snapshot-20260525",
                    "export_window": "window-20260525",
                    "manifest_digest_prefix": "not-a-digest",
                },
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "manifest_digest_prefix must be a hex hash prefix"
        else:
            raise AssertionError("expected 400")


def test_generated_crawler_learning_snapshot_manifest_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-inspired-generated-learning-snapshot-manifest-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_snapshot_manifest_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_snapshot_manifest_profile(
            limit=25,
            manifest_status="recorded",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=25, manifest_status="recorded")


def test_generated_crawler_learning_snapshot_export_work_items_enqueue_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-enqueue-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.enqueue_learning_snapshot_export_work_items",
        return_value=expected,
    ) as mock_enqueue:
        result = routes_generated_scripts.enqueue_generated_crawler_learning_snapshot_export_work_items(
            {
                "limit": 25,
                "manifest_status": "recorded",
                "export_kind": "compact_learning_rows",
            },
            db=db,
        )

    assert result == expected
    mock_enqueue.assert_called_once_with(
        db,
        limit=25,
        manifest_status="recorded",
        export_kind="compact_learning_rows",
    )


def test_generated_crawler_learning_snapshot_export_work_items_enqueue_route_maps_validation_to_400() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.enqueue_learning_snapshot_export_work_items",
        side_effect=ValueError("export_kind must be one of compact_learning_rows, holdout_learning_rows"),
    ):
        try:
            routes_generated_scripts.enqueue_generated_crawler_learning_snapshot_export_work_items(
                {"export_kind": "bad"},
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "export_kind must be one of compact_learning_rows, holdout_learning_rows"
        else:
            raise AssertionError("expected 400")


def test_generated_crawler_learning_snapshot_export_work_item_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_snapshot_export_work_item_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_snapshot_export_work_item_profile(
            limit=25,
            export_status="pending",
            snapshot_id="snapshot-20260525",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        export_status="pending",
        snapshot_id="snapshot-20260525",
    )


def test_generated_crawler_learning_snapshot_export_work_item_claim_next_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-claim-next-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_learning_snapshot_export_work_item",
        return_value=expected,
    ) as mock_claim:
        result = routes_generated_scripts.claim_next_generated_crawler_learning_snapshot_export_work_item(
            {"worker_id": "worker-a", "visibility_timeout_seconds": 120},
            db=db,
        )

    assert result == expected
    mock_claim.assert_called_once_with(db, worker_id="worker-a", visibility_timeout_seconds=120)


def test_generated_crawler_learning_snapshot_export_work_item_heartbeat_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-heartbeat-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.heartbeat_learning_snapshot_export_work_item",
        return_value=expected,
    ) as mock_heartbeat:
        result = routes_generated_scripts.heartbeat_generated_crawler_learning_snapshot_export_work_item(
            42,
            {
                "worker_id": "worker-a",
                "claim_token": "token",
                "worker_stage": "exporting",
                "progress_summary": {"row_count": 100},
            },
            db=db,
        )

    assert result == expected
    mock_heartbeat.assert_called_once_with(
        db,
        work_item_id=42,
        worker_id="worker-a",
        claim_token="token",
        worker_stage="exporting",
        progress_summary={"row_count": 100},
    )


def test_generated_crawler_learning_snapshot_export_work_item_complete_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-completion-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.complete_learning_snapshot_export_work_item",
        return_value=expected,
    ) as mock_complete:
        result = routes_generated_scripts.complete_generated_crawler_learning_snapshot_export_work_item(
            42,
            {
                "worker_id": "worker-a",
                "claim_token": "token",
                "completion_status": "completed",
                "completion_summary": {"row_count": 100},
            },
            db=db,
        )

    assert result == expected
    mock_complete.assert_called_once_with(
        db,
        work_item_id=42,
        worker_id="worker-a",
        claim_token="token",
        completion_status="completed",
        completion_summary={"row_count": 100},
    )


def test_generated_crawler_learning_snapshot_export_work_item_reclaim_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {
        "profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-expired-claim-reclaim-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.reclaim_expired_learning_snapshot_export_work_items",
        return_value=expected,
    ) as mock_reclaim:
        result = routes_generated_scripts.reclaim_expired_generated_crawler_learning_snapshot_export_work_items(
            {"limit": 25, "max_attempt_count": 4},
            db=db,
        )

    assert result == expected
    mock_reclaim.assert_called_once_with(db, limit=25, max_attempt_count=4)


def test_generated_crawler_learning_snapshot_export_work_item_process_claimed_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-inspired-generated-learning-snapshot-export-work-item-process-claimed-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.process_claimed_learning_snapshot_export_work_item",
        return_value=expected,
    ) as mock_process:
        result = routes_generated_scripts.process_claimed_generated_crawler_learning_snapshot_export_work_item(
            42,
            {"worker_id": "worker-a", "claim_token": "token", "complete": False},
            db=db,
        )

    assert result == expected
    mock_process.assert_called_once_with(
        db,
        work_item_id=42,
        worker_id="worker-a",
        claim_token="token",
        complete=False,
    )


def test_generated_crawler_learning_snapshot_export_result_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-inspired-generated-learning-snapshot-export-result-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_snapshot_export_result_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_snapshot_export_result_profile(
            limit=25,
            result_status="completed",
            snapshot_id="snapshot-20260525",
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        result_status="completed",
        snapshot_id="snapshot-20260525",
    )


def test_generated_crawler_learning_snapshot_export_artifact_fixity_profile_route_delegates_filters() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_snapshot_export_artifact_fixity_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.list_generated_crawler_learning_snapshot_export_artifact_fixity_profile(
            limit=25,
            result_status="completed",
            snapshot_id="snapshot-20260525",
            max_artifact_bytes=2048,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        result_status="completed",
        snapshot_id="snapshot-20260525",
        max_artifact_bytes=2048,
    )


def test_generated_crawler_learning_snapshot_export_artifact_fixity_record_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {
        "profile": "delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-batch-v1"
    }

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.record_learning_snapshot_export_artifact_fixity",
        return_value=expected,
    ) as mock_record:
        result = routes_generated_scripts.record_generated_crawler_learning_snapshot_export_artifact_fixity(
            {
                "limit": 25,
                "result_status": "completed",
                "snapshot_id": "snapshot-20260525",
                "max_artifact_bytes": 2048,
            },
            db=db,
        )

    assert result == expected
    mock_record.assert_called_once_with(
        db,
        limit=25,
        result_status="completed",
        snapshot_id="snapshot-20260525",
        max_artifact_bytes=2048,
    )


def test_generated_crawler_learning_snapshot_export_worker_tick_route_delegates_payload() -> None:
    db = MagicMock()
    expected = {"profile": "delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.learning_snapshot_export_worker_tick",
        return_value=expected,
    ) as mock_tick:
        result = routes_generated_scripts.run_generated_crawler_learning_snapshot_export_worker_tick(
            {
                "worker_id": "snapshot-worker-a",
                "visibility_timeout_seconds": 180,
                "complete": False,
            },
            db=db,
        )

    assert result == expected
    mock_tick.assert_called_once_with(
        db,
        worker_id="snapshot-worker-a",
        visibility_timeout_seconds=180,
        complete=False,
    )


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
        automation_status=None,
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
        automation_status=None,
        visibility_timeout_seconds=45,
    )


def test_generated_crawler_automation_request_claim_next_route_delegates_automation_status_filter() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_claim_next:
        result = routes_generated_scripts.claim_next_generated_crawler_automation_request(
            {
                "worker_id": "repair-worker",
                "automation_kind": "repair",
                "automation_status": "selector_drift_repair_candidate",
                "visibility_timeout_seconds": 45,
            },
            db=db,
        )

    assert result == expected
    mock_claim_next.assert_called_once_with(
        db,
        worker_id="repair-worker",
        automation_kind="repair",
        automation_status="selector_drift_repair_candidate",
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


def test_generated_site_crawler_frontier_result_handoff_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-frontier-result-handoff-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.frontier_result_handoff_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.get_generated_site_crawler_frontier_result_handoff_profile(
            41,
            limit=25,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        crawler_id=41,
        limit=25,
    )


def test_generated_site_crawler_frontier_payload_writer_candidate_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-frontier-payload-writer-candidate-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.frontier_payload_writer_candidate_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.get_generated_site_crawler_frontier_payload_writer_candidate_profile(
            41,
            limit=25,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        crawler_id=41,
        limit=25,
    )


def test_generated_site_crawler_frontier_payload_extraction_write_route_delegates() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-frontier-payload-extraction-write-next-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.write_next_frontier_payload_candidate",
        return_value=expected,
    ) as mock_write:
        result = routes_generated_scripts.write_next_generated_site_crawler_frontier_payload_candidate(
            41,
            {
                "limit": 25,
                "max_source_bytes": 1024,
                "max_text_chars": 500,
                "apply": True,
            },
            db=db,
        )

    assert result == expected
    mock_write.assert_called_once_with(
        db,
        crawler_id=41,
        limit=25,
        max_source_bytes=1024,
        max_text_chars=500,
        apply=True,
    )


def test_generated_site_crawler_payload_extraction_work_item_heartbeat_route_delegates() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-payload-extraction-work-item-heartbeat-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.heartbeat_payload_extraction_work_item",
        return_value=expected,
    ) as mock_heartbeat:
        result = routes_generated_scripts.heartbeat_generated_site_crawler_payload_extraction_work_item(
            801,
            {
                "worker_id": "payload-worker-a",
                "claim_token": "claim-token-a",
                "worker_stage": "reading_source",
                "progress_summary": {"phase": "source_read"},
            },
            db=db,
        )

    assert result == expected
    mock_heartbeat.assert_called_once_with(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="claim-token-a",
        worker_stage="reading_source",
        progress_summary={"phase": "source_read"},
    )


def test_generated_site_crawler_payload_extraction_work_item_renew_route_delegates() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-payload-extraction-work-item-claim-renewal-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.renew_payload_extraction_work_item_claim",
        return_value=expected,
    ) as mock_renew:
        result = routes_generated_scripts.renew_generated_site_crawler_payload_extraction_work_item_claim(
            801,
            {
                "worker_id": "payload-worker-a",
                "claim_token": "claim-token-a",
                "visibility_timeout_seconds": 120,
            },
            db=db,
        )

    assert result == expected
    mock_renew.assert_called_once_with(
        db,
        work_item_id=801,
        worker_id="payload-worker-a",
        claim_token="claim-token-a",
        visibility_timeout_seconds=120,
    )


def test_generated_site_crawler_payload_extraction_work_item_liveness_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-payload-extraction-work-item-liveness-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_extraction_work_item_liveness_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.get_generated_site_crawler_payload_extraction_work_item_liveness_profile(
            heartbeat_stale_after_seconds=90,
            limit=25,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        heartbeat_stale_after_seconds=90,
        limit=25,
    )


def test_generated_site_crawler_payload_extraction_worker_lease_routes_delegate() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.acquire_payload_extraction_worker_lease",
        return_value={"profile": "generated-site-crawler-payload-extraction-worker-lease-acquire-v1"},
    ) as mock_acquire:
        assert routes_generated_scripts.acquire_generated_site_crawler_payload_extraction_worker_lease(
            {
                "worker_id": "payload-worker-a",
                "worker_group": "primary",
                "lease_duration_seconds": 60,
                "heartbeat_interval_seconds": 15,
            },
            db=db,
        )["profile"] == "generated-site-crawler-payload-extraction-worker-lease-acquire-v1"

    mock_acquire.assert_called_once_with(
        db,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_duration_seconds=60,
        heartbeat_interval_seconds=15,
    )

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.renew_payload_extraction_worker_lease",
        return_value={"profile": "generated-site-crawler-payload-extraction-worker-lease-renewal-v1"},
    ) as mock_renew:
        routes_generated_scripts.renew_generated_site_crawler_payload_extraction_worker_lease(
            {"worker_id": "payload-worker-a", "worker_group": "primary", "lease_generation": 3},
            db=db,
        )

    mock_renew.assert_called_once_with(
        db,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
    )

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.release_payload_extraction_worker_lease",
        return_value={"profile": "generated-site-crawler-payload-extraction-worker-lease-release-v1"},
    ) as mock_release:
        routes_generated_scripts.release_generated_site_crawler_payload_extraction_worker_lease(
            {"worker_id": "payload-worker-a", "worker_group": "primary", "lease_generation": 3},
            db=db,
        )

    mock_release.assert_called_once_with(
        db,
        worker_id="payload-worker-a",
        worker_group="primary",
        lease_generation=3,
    )

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.expire_stale_payload_extraction_worker_leases",
        return_value={"profile": "generated-site-crawler-payload-extraction-worker-lease-expire-stale-v1"},
    ) as mock_expire:
        routes_generated_scripts.expire_stale_generated_site_crawler_payload_extraction_worker_leases(
            {"limit": 25, "worker_group": "primary"},
            db=db,
        )

    mock_expire.assert_called_once_with(db, limit=25, worker_group="primary")

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_extraction_worker_lease_liveness_profile",
        return_value={"profile": "generated-site-crawler-payload-extraction-worker-lease-liveness-profile-v1"},
    ) as mock_profile:
        routes_generated_scripts.get_generated_site_crawler_payload_extraction_worker_lease_liveness_profile(
            limit=25,
            worker_group="primary",
            db=db,
        )

    mock_profile.assert_called_once_with(db, limit=25, worker_group="primary")


def test_generated_site_crawler_payload_extraction_worker_fleet_profile_route_delegates() -> None:
    db = MagicMock()
    expected = {"profile": "generated-site-crawler-payload-extraction-worker-fleet-profile-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.site_crawler_service.payload_extraction_worker_fleet_profile",
        return_value=expected,
    ) as mock_profile:
        result = routes_generated_scripts.get_generated_site_crawler_payload_extraction_worker_fleet_profile(
            limit=25,
            worker_group="primary",
            heartbeat_stale_after_seconds=90,
            target_ready_backlog_per_worker=10,
            max_recommended_worker_count=200,
            db=db,
        )

    assert result == expected
    mock_profile.assert_called_once_with(
        db,
        limit=25,
        worker_group="primary",
        heartbeat_stale_after_seconds=90,
        target_ready_backlog_per_worker=10,
        max_recommended_worker_count=200,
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
