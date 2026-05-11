from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from webarchiver.application.generated_runs import (
    GeneratedScriptRunService,
    record_generated_script_run,
    serialize_generated_script_run,
)


class _FakeDb:
    def __init__(self) -> None:
        self.added = []
        self.flushed = False

    def add(self, row) -> None:
        row.id = 77
        self.added.append(row)

    def flush(self) -> None:
        self.flushed = True


def test_record_generated_script_run_persists_auditable_evidence() -> None:
    db = _FakeDb()

    run = record_generated_script_run(
        db,
        script_id=12,
        samples=[{"url": "https://example.com/article/1"}],
        profile={"stage": "profile", "lineage": {"model": "gpt-5.5"}},
        generation={"stage": "generate", "script_name": "generated_example"},
        evaluation={"stage": "evaluate", "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"}},
        registration={"script_id": 12, "status": "trial"},
        provider="claude",
        pipeline_stage="evaluate",
        acceptance={"status": "accepted", "reason": "all_trials_succeeded"},
        lineage={
            "model": "gpt-5.5",
            "provider_id": "codex_local",
            "provider_name": "codex-local",
            "base_url": "https://codex-compatible.example/v1",
            "wire_api": "responses",
            "api_key": "must-not-persist",
            "openai_api_key": "must-not-persist",
            "session_token": "must-not-persist",
        },
    )

    assert db.flushed is True
    assert db.added == [run]
    assert run.id == 77
    assert run.script_id == 12
    assert run.provider == "claude"
    assert run.pipeline_stage == "evaluate"
    assert run.acceptance_status == "accepted"
    assert run.acceptance_reason == "all_trials_succeeded"
    assert run.model == "gpt-5.5"
    assert run.provider_id == "codex_local"
    assert run.provider_name == "codex-local"
    assert run.base_url == "https://codex-compatible.example/v1"
    assert run.wire_api == "responses"
    assert run.samples_json == [{"url": "https://example.com/article/1"}]
    assert run.profile_json["stage"] == "profile"
    assert run.generation_json["script_name"] == "generated_example"
    assert run.evaluation_json["stage"] == "evaluate"
    assert "api_key" not in run.lineage_json
    assert "openai_api_key" not in run.lineage_json
    assert "session_token" not in run.lineage_json


def test_serialize_generated_script_run_returns_public_payload() -> None:
    created_at = datetime(2026, 5, 11, 12, 30, tzinfo=timezone.utc)
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[{"url": "https://example.com/article/1"}],
        profile_json={"stage": "profile"},
        generation_json={"stage": "generate"},
        evaluation_json={"stage": "evaluate"},
        registration_json={"script_id": 12, "status": "trial"},
        lineage_json={"model": "gpt-5.5", "provider_id": "codex_local"},
        created_at=created_at,
    )

    assert serialize_generated_script_run(row) == {
        "id": 77,
        "script_id": 12,
        "provider": "claude",
        "pipeline_stage": "evaluate",
        "status": "generated",
        "model": "gpt-5.5",
        "provider_id": "codex_local",
        "provider_name": "codex-local",
        "base_url": "https://codex-compatible.example/v1",
        "wire_api": "responses",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "samples": [{"url": "https://example.com/article/1"}],
        "profile": {"stage": "profile"},
        "generation": {"stage": "generate"},
        "evaluation": {"stage": "evaluate"},
        "registration": {"script_id": 12, "status": "trial"},
        "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
        "created_at": "2026-05-11T12:30:00+00:00",
    }


def test_generated_script_run_service_returns_serialized_row() -> None:
    row = SimpleNamespace(
        id=77,
        script_id=12,
        provider="claude",
        pipeline_stage="evaluate",
        status="generated",
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        acceptance_status="accepted",
        acceptance_reason="all_trials_succeeded",
        samples_json=[],
        profile_json={},
        generation_json={},
        evaluation_json={},
        registration_json={},
        lineage_json={},
        created_at=None,
    )
    query = SimpleNamespace(filter=lambda *_args: SimpleNamespace(one_or_none=lambda: row))
    db = SimpleNamespace(query=lambda _model: query)

    service = GeneratedScriptRunService()

    assert service.get_generated_script_run(db, 77)["id"] == 77
