from __future__ import annotations

from datetime import datetime, timezone

from webarchiver.application.generated_runs import GeneratedScriptRunService, serialize_generated_script_run_summary
from webarchiver.db.models import GeneratedScriptRun


def test_generated_script_run_summary_is_in_memory_shape() -> None:
    run = GeneratedScriptRun(
        id=12,
        script_id=7,
        provider="codex",
        pipeline_stage="accepted",
        status="completed",
        model="gpt-5",
        acceptance_status="accepted",
        created_at=datetime(2026, 5, 30, 12, tzinfo=timezone.utc),
    )

    result = serialize_generated_script_run_summary(run)

    assert result["id"] == 12
    assert result["script_id"] == 7
    assert result["status"] == "completed"
    assert result["created_at"] == "2026-05-30T12:00:00+00:00"


def test_generated_script_run_service_exposes_current_listing_methods() -> None:
    service = GeneratedScriptRunService()

    assert callable(service.list_generated_script_runs)
    assert callable(service.get_generated_script_run)
