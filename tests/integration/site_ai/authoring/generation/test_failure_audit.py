from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.generation.errors import AgentWorkflowAdapterError
from aichiver.site_ai.authoring.generation.workflow_adapter import (
    agent_workflow_generation_failure,
)
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.workflow.runner import GenerationRequest
from aichiver.site_ai.workflow.state import OP_REUSE


def test_generation_failure_records_sealed_broker_usage_without_masking_error(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "failed-generation-candidate"
    workspace.mkdir()

    class GenerationFailure(RuntimeError):
        def __init__(self) -> None:
            self.metrics = {
                "elapsed_seconds": 1.25,
                "model_invoked": True,
                "run_id": "provider-controlled-run-id",
                "authoring_tool_audit": {
                    "events": [
                        {
                            "tool_name": "provider-private-tool-name",
                            "arguments": "provider-private-arguments",
                        }
                    ]
                },
            }
            super().__init__("original generation failure")

    failure = GenerationFailure()

    def generate(**_kwargs: object) -> dict[str, object]:
        raise failure

    generator = harness.adapter(generation=generate)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(GenerationFailure) as raised:
            generator.generate(
                GenerationRequest(
                    job=harness.job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )

    assert raised.value is failure
    assert len(generator.generation_metrics_history) == 1
    metric = generator.generation_metrics_history[0]
    usage = metric["authoring_tool_usage"]
    assert metric["elapsed_seconds"] == 1.25
    assert metric["run_id"] != "provider-controlled-run-id"
    assert usage["state"] == "sealed"
    assert usage["accepted_tool_calls"] == 0
    assert usage["usage_binding"] != metric["run_id"]
    assert usage["usage_binding"] == metric["generation_invocation_id"]
    audit = metric["authoring_tool_audit"]
    assert audit["state"] == "sealed"
    assert audit["ledger_id"] == usage["ledger_id"]
    assert audit["events"] == []
    audit_paths = list(
        (harness.tmp_path / "runs").glob(
            "job-*-authoring-*/audit/supervisor_events.jsonl"
        )
    )
    assert len(audit_paths) == 1
    persisted = audit_paths[0].read_text(encoding="utf-8")
    event = json.loads(persisted)
    assert event == {"event": "authoring_tool_audit", **audit}
    assert "provider-private" not in persisted


def test_public_metrics_cannot_spoof_private_generation_failure_ledger(
    harness: SimpleNamespace,
) -> None:
    generator = harness.adapter(generation=lambda **_kwargs: {})
    # The benchmark accessor accepts the exact production adapter, but never
    # treats its mutable public telemetry as provenance for failure taxonomy.
    generator.generation_metrics_history.append(
        {
            "generation_failure": {
                "profile": "aichiver-site-ai-generation-failure-v1",
                "phase": "provider_turn",
                "action": "transport_error",
            }
        }
    )
    assert agent_workflow_generation_failure(generator, 1) is None


def test_non_mapping_generation_result_still_records_sealed_audit(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "non-mapping-generation-candidate"
    workspace.mkdir()
    generator = harness.adapter(generation=lambda **_kwargs: "invalid")

    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="invalid result",
        ):
            generator.generate(
                GenerationRequest(
                    job=harness.job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )

    assert len(generator.generation_metrics_history) == 1
    metric = generator.generation_metrics_history[0]
    assert metric["authoring_tool_usage"]["state"] == "sealed"
    assert metric["authoring_tool_audit"]["state"] == "sealed"

