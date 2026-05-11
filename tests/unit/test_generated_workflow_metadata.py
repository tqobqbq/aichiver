from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.generated_workflow import GeneratedScriptWorkflow


def test_generated_workflow_type_exists() -> None:
    workflow = GeneratedScriptWorkflow()
    assert workflow is not None


def test_generated_workflow_returns_staged_metadata() -> None:
    db = MagicMock()
    script = SimpleNamespace(id=9, status=SimpleNamespace(value="draft"))

    provider = MagicMock()
    provider.evaluate.return_value = {"stage": "evaluate", "trial_count": 0, "successful_validated_trials": 0}
    analyze_domain_fn = MagicMock(
        return_value={"stage": "profile", "suggested_script_name": "generated_example", "signals": {"thread": True}}
    )
    generate_script_fn = MagicMock(
        return_value={
            "stage": "generate",
            "script_name": "generated_example",
            "script_path": "/tmp/generated_example.py",
            "notes": ["ok"],
        }
    )
    register_generated_script_fn = MagicMock(return_value=script)
    get_router_map_fn = MagicMock(return_value={})
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        analyze_domain_fn=analyze_domain_fn,
        generate_script_fn=generate_script_fn,
        register_generated_script_fn=register_generated_script_fn,
        get_router_map_fn=get_router_map_fn,
    )
    result = workflow.create_and_optionally_trial(
        db,
        samples=[{"url": "https://example.com/thread/1"}],
        apex_domain="example.com",
    )

    analyze_domain_fn.assert_called_once_with(provider, [{"url": "https://example.com/thread/1"}])
    generate_script_fn.assert_called_once_with(
        provider,
        {"stage": "profile", "suggested_script_name": "generated_example", "signals": {"thread": True}},
        [{"url": "https://example.com/thread/1"}],
    )
    provider.evaluate.assert_called_once_with(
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
