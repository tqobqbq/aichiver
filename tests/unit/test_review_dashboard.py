from pathlib import Path
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_review_dashboard import review_dashboard


def test_review_dashboard_route_exists() -> None:
    assert callable(review_dashboard)


def test_review_dashboard_returns_review_note_fields(tmp_path) -> None:
    script_path = tmp_path / "script.py"
    script_path.write_text("# source", encoding="utf-8")
    script = type(
        "Script",
        (),
        {
            "id": 3,
            "script_path": str(script_path),
            "status": type("Status", (), {"value": "validated"})(),
            "is_active": True,
            "reviewed_at": None,
            "review_note": "checked",
        },
    )()
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = script

    with patch("webarchiver.api.routes_review_dashboard.service.get_router_map", return_value={}), patch(
        "webarchiver.api.routes_review_dashboard.service.relative_script_path", return_value="generated/script.py"
    ), patch(
        "webarchiver.api.routes_review_dashboard.service.get_script_trial_summary",
        return_value={"successful_validated_trials": 1, "can_enable_real_ddl": False},
    ):
        result = review_dashboard(3, db)

    assert result["script"]["reviewed_at"] is None
    assert result["script"]["review_note"] == "checked"
    assert "reviewed_by" not in result["script"]
