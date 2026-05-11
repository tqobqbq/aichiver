from unittest.mock import MagicMock, patch

from webarchiver.api.routes_scripts import approve_script, enable_script_ddl, list_scripts, run_script_trial_batch, script_trials


def test_script_api_routes_exist() -> None:
    assert callable(list_scripts)
    assert callable(script_trials)
    assert callable(approve_script)
    assert callable(enable_script_ddl)
    assert callable(run_script_trial_batch)


def test_list_scripts_returns_review_note_fields() -> None:
    script = type(
        "Script",
        (),
        {
            "id": 1,
            "script_path": "scripts/generated/example.py",
            "status": type("Status", (), {"value": "validated"})(),
            "reviewed_at": None,
            "review_note": "looks good",
            "is_active": True,
        },
    )()
    db = MagicMock()
    db.query.return_value.order_by.return_value.all.return_value = [script]

    result = list_scripts(db)

    assert result["items"][0]["reviewed_at"] is None
    assert result["items"][0]["review_note"] == "looks good"
    assert "reviewed_by" not in result["items"][0]


def test_approve_script_passes_review_note_to_helper() -> None:
    db = MagicMock()
    expected = {"script_id": 7}

    with patch("webarchiver.api.routes_scripts.governance_service.review_script", return_value=expected) as mock_review:
        result = approve_script(7, {"review_note": "ok", "activate": True}, db)

    assert result == expected
    mock_review.assert_called_once_with(db, script_id=7, review_note="ok", activate=True)


def test_trial_batch_uses_urls_without_workspace_id() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_scripts.service.capture_url_with_script",
        return_value={"capture_id": 11, "capture_kind": "get"},
    ) as mock_capture, patch(
        "webarchiver.api.routes_scripts.governance_service.get_script_trial_summary",
        return_value={"successful_validated_trials": 1, "can_enable_real_ddl": False},
    ):
        result = run_script_trial_batch(7, {"urls": ["https://example.com"]}, db)

    assert result["count"] == 1
    mock_capture.assert_called_once_with(db, url="https://example.com", script_id=7)
