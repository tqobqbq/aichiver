from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.generated_workflow import GeneratedScriptWorkflow


def test_generated_workflow_type_exists() -> None:
    workflow = GeneratedScriptWorkflow()
    assert workflow is not None


def test_generated_workflow_returns_staged_metadata() -> None:
    workflow = GeneratedScriptWorkflow()
    db = MagicMock()
    script = SimpleNamespace(id=9, status=SimpleNamespace(value="draft"))

    with patch.object(
        workflow.provider,
        "profile",
        return_value={"stage": "profile", "suggested_script_name": "generated_example", "signals": {"thread": True}},
    ) as mock_profile, patch.object(
        workflow.provider,
        "generate",
        return_value={"stage": "generate", "script_name": "generated_example", "script_path": "/tmp/generated_example.py", "notes": ["ok"]},
    ) as mock_generate, patch.object(
        workflow.provider,
        "evaluate",
        return_value={"stage": "evaluate", "trial_count": 0, "successful_validated_trials": 0},
    ) as mock_evaluate, patch(
        "webarchiver.generated_workflow.register_generated_script_for_domain",
        return_value=script,
    ), patch("webarchiver.generated_workflow.get_router_map", return_value={}):
        result = workflow.create_and_optionally_trial(
            db,
            samples=[{"url": "https://example.com/thread/1"}],
            apex_domain="example.com",
        )

    mock_profile.assert_called_once_with(samples=[{"url": "https://example.com/thread/1"}])
    mock_generate.assert_called_once_with(
        profile={"stage": "profile", "suggested_script_name": "generated_example", "signals": {"thread": True}},
        samples=[{"url": "https://example.com/thread/1"}],
    )
    mock_evaluate.assert_called_once_with(
        archive_service=workflow.archive_service,
        db=db,
        script_id=9,
        trial_urls=None,
    )
    assert result["profile"] == {"stage": "profile", "suggested_script_name": "generated_example", "signals": {"thread": True}}
    assert result["generation"] == {"stage": "generate", "script_name": "generated_example", "script_path": "/tmp/generated_example.py", "notes": ["ok"]}
    assert result["evaluation"] == {"stage": "evaluate", "trial_count": 0, "successful_validated_trials": 0}
    assert result["registration"] == {
        "script_id": 9,
        "status": "draft",
        "router_registered": False,
        "router_target": None,
    }
