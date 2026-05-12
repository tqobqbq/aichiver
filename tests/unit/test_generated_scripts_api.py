from unittest.mock import MagicMock, patch

from webarchiver.api import routes_generated_scripts
from webarchiver.api.routes_generated_scripts import (
    create_benchmark_dataset,
    create_generated_script,
    get_generated_script_run,
    list_generated_scripts,
)
from webarchiver.ai.codex_config import CodexAIConfigError
from webarchiver.ai.providers.claude import LLMProviderError, LLMProviderOutputError


def test_generated_scripts_route_exists() -> None:
    assert callable(create_generated_script)
    assert callable(getattr(routes_generated_scripts, "list_generated_script_runs", None))
    assert callable(get_generated_script_run)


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
    )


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
