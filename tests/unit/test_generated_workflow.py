from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.generated_workflow import GeneratedScriptWorkflow


def test_generated_workflow_exists() -> None:
    workflow = GeneratedScriptWorkflow()
    assert workflow is not None


def test_generated_workflow_runs_trials_without_workspace_id() -> None:
    workflow = GeneratedScriptWorkflow()
    workflow.archive_service = MagicMock()
    workflow.archive_service.capture_url_with_script.return_value = {"capture_id": 11, "capture_kind": "get"}
    db = MagicMock()
    script = SimpleNamespace(id=7, status=SimpleNamespace(value="draft"))

    with patch("webarchiver.generated_workflow.analyze_domain", return_value={}), patch(
        "webarchiver.generated_workflow.generate_script",
        return_value={"script_path": "/tmp/generated.py", "script_name": "generated"},
    ), patch("webarchiver.generated_workflow.register_generated_script", return_value=script), patch(
        "webarchiver.generated_workflow.get_router_map", return_value={"example.com": "generated/generated.py"}
    ):
        result = workflow.create_and_optionally_trial(
            db,
            samples=[{"url": "https://example.com"}],
            apex_domain="example.com",
            trial_urls=["https://example.com/article"],
        )

    assert result["evaluation"]["trial_results"] == [{"capture_id": 11, "capture_kind": "get"}]
    workflow.archive_service.capture_url_with_script.assert_called_once_with(
        db,
        url="https://example.com/article",
        script_id=7,
    )


def test_generated_workflow_keeps_legacy_generate_extractor_alias() -> None:
    from webarchiver.generated_workflow import generate_extractor, generate_script

    assert generate_extractor is generate_script
