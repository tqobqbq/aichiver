from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.generated_workflow import GeneratedScriptWorkflow
from webarchiver.generated_workflow import generate_extractor, generate_script


def test_generated_workflow_exists() -> None:
    workflow = GeneratedScriptWorkflow()
    assert workflow is not None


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
