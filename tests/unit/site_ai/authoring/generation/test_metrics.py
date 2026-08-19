from __future__ import annotations

import json
from pathlib import Path

import pytest

from aichiver.site_ai.authoring.generation.errors import AgentWorkflowAdapterError
from aichiver.site_ai.authoring.generation.metrics import GenerationMetricsRecorder


def test_invalid_broker_audit_is_replaced_without_retaining_raw_values(
    tmp_path: Path,
) -> None:
    secret = "PRIVATE_INVALID_AUDIT"
    run_id = "job-91-authoring-invalid-audit"

    class Broker:
        @staticmethod
        def usage_snapshot() -> dict[str, object]:
            return {
                "profile": "aichiver-authoring-tool-usage-v1",
                "ledger_id": "a" * 32,
                "usage_binding": run_id,
                "state": "sealed",
                "limit": 10,
                "attempted_tool_calls": 0,
                "accepted_tool_calls": 0,
                "completed_tool_calls": 0,
                "failed_tool_calls": 0,
                "in_flight_tool_calls": 0,
                "rejected_tool_calls": 0,
                "response_delivery_failures": 0,
                "exhausted": False,
            }

        @staticmethod
        def audit_snapshot() -> dict[str, object]:
            return {
                "profile": "aichiver-authoring-tool-audit-v4",
                "ledger_id": "a" * 32,
                "usage_binding": run_id,
                "state": "sealed",
                "events": [],
                "closure": {
                    "profile": "aichiver-authoring-closure-audit-v2",
                    "lifetime_state": "sealed",
                    "state": "open",
                    "events": [],
                    "raw_result": secret,
                },
            }

    recorder = GenerationMetricsRecorder(
        run_root=tmp_path / "runs",
        repo_root=tmp_path / "repo",
    )
    with pytest.raises(
        AgentWorkflowAdapterError,
        match="audit is unavailable",
    ):
        recorder.record(
            {"authoring_tool_audit": {"provider_raw": secret}},
            broker=Broker(),  # type: ignore[arg-type]
            run_id=run_id,
            expected_limit=10,
            preserve_error=False,
        )

    rendered = json.dumps(recorder.history, sort_keys=True)
    assert secret not in rendered
    assert recorder.history[-1]["authoring_tool_audit"] == {
        "profile": "unavailable",
        "usage_binding": run_id,
        "state": "unavailable",
        "events": [],
    }
