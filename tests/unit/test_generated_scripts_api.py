from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from webarchiver.api import routes_generated_scripts
from webarchiver.api.routes_generated_scripts import create_generated_script, get_generated_script_run, list_generated_scripts
from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError


def test_create_generated_script_passes_trial_urls() -> None:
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
        benchmark_cases=None,
        summarize_samples=False,
        use_generated_spec=False,
    )


def test_create_generated_script_passes_inline_benchmark_cases() -> None:
    db = MagicMock()
    expected = {"script_id": 3, "benchmark_case_count": 1}

    with patch(
        "webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial",
        return_value=expected,
    ) as mock_create:
        result = create_generated_script(
            {
                "samples": [{"url": "https://example.com"}],
                "benchmark_cases": [
                    {
                        "url": " https://example.com/article ",
                        "expected_capture_kind": "get",
                        "metadata": {"kind": "article"},
                    }
                ],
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
        benchmark_cases=[
            {
                "url": "https://example.com/article",
                "expected_capture_kind": "get",
                "metadata": {"kind": "article"},
            }
        ],
        summarize_samples=False,
        use_generated_spec=False,
    )


def test_create_generated_script_rejects_invalid_benchmark_cases_before_workflow() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial") as mock_create:
        try:
            create_generated_script(
                {
                    "samples": [{"url": "https://example.com"}],
                    "benchmark_cases": [{"url": 0}],
                },
                db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "benchmark_cases must contain string url values"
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
        benchmark_cases=None,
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
        benchmark_cases=None,
        summarize_samples=False,
        use_generated_spec=True,
    )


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
            automation_kind="schedule",
            db=db,
        )

    assert result == expected
    mock_list.assert_called_once_with(db, limit=25, status="pending", automation_kind="schedule")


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
            assert getattr(exc, "detail") == "automation_kind must be schedule"
        else:
            raise AssertionError("expected 400")

    mock_list.assert_not_called()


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
                "automation_kind": "schedule",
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
        automation_kind="schedule",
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
                "automation_kind must be schedule",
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
            {"reviewer": "erin", "limit": 5, "automation_kind": "schedule"},
            db=db,
        )

    assert result == expected
    mock_requeue.assert_called_once_with(db, reviewer="erin", limit=5, automation_kind="schedule")


def test_requeue_dead_letter_generated_crawler_automation_requests_route_rejects_invalid_input() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service."
        "requeue_dead_letter_generated_crawler_automation_requests",
    ) as mock_requeue:
        for payload, detail in (
            ({"reviewer": " "}, "reviewer is required"),
            ({"reviewer": "erin", "automation_kind": "crawler"}, "automation_kind must be schedule"),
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


def test_generated_crawler_automation_request_claim_next_route_delegates_automation_kind_filter() -> None:
    db = MagicMock()
    expected = {"profile": "temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1"}

    with patch(
        "webarchiver.api.routes_generated_scripts.run_service.claim_next_generated_crawler_automation_request",
        return_value=expected,
    ) as mock_claim_next:
        result = routes_generated_scripts.claim_next_generated_crawler_automation_request(
            {"worker_id": "schedule-worker", "automation_kind": "schedule", "visibility_timeout_seconds": 45},
            db=db,
        )

    assert result == expected
    mock_claim_next.assert_called_once_with(
        db,
        worker_id="schedule-worker",
        automation_kind="schedule",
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
                "worker_id": "schedule-worker",
                "automation_kind": "schedule",
                "automation_status": "site_crawler_schedule_due",
                "visibility_timeout_seconds": 45,
            },
            db=db,
        )

    assert result == expected
    mock_claim_next.assert_called_once_with(
        db,
        worker_id="schedule-worker",
        automation_kind="schedule",
        automation_status="site_crawler_schedule_due",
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
            assert getattr(exc, "detail") == "automation_kind must be schedule"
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
        benchmark_cases=None,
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


def test_create_generated_script_returns_staged_workflow_payload() -> None:
    db = MagicMock()
    staged = {
        "profile": {"stage": "profile"},
        "generation": {"stage": "generate"},
        "evaluation": {"stage": "evaluate", "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"}},
        "registration": {"script_id": 5, "status": "draft"},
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
