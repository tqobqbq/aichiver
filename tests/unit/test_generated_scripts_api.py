from unittest.mock import MagicMock, patch

from webarchiver.api.routes_generated_scripts import create_generated_script


def test_generated_scripts_route_exists() -> None:
    assert callable(create_generated_script)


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
    )


def test_create_generated_script_returns_staged_workflow_payload() -> None:
    db = MagicMock()
    staged = {
        "profile": {"stage": "profile"},
        "generation": {"stage": "generate"},
        "evaluation": {"stage": "evaluate"},
        "registration": {"script_id": 5, "status": "draft", "router_registered": False, "router_target": None},
    }

    with patch("webarchiver.api.routes_generated_scripts.workflow.create_and_optionally_trial", return_value=staged):
        result = create_generated_script({"samples": []}, db)

    assert result == staged
