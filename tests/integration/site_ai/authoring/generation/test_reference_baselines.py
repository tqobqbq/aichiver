from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.generation.errors import (
    AgentWorkflowAdapterError,
)
from aichiver.site_ai.authoring.generation.workflow_adapter import (
    AgentWorkflowGenerator,
)
from aichiver.site_ai.authoring.review import assets as review_assets
from aichiver.site_ai.authoring.review import paths as review_paths
from aichiver.site_ai.authoring.review import promotion as review_promotion
from aichiver.site_ai.authoring.review import snapshots as review_snapshots
from aichiver.site_ai.authoring.tools import broker as authoring_broker
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.workflow.runner import GenerationDisposition, GenerationRequest
from aichiver.site_ai.workflow.state import OP_REUSE


def test_generation_pins_and_attests_the_configured_reference_snapshot(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "pinned-candidate"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    reference = harness.tmp_path / "pinned-reference"
    reference.mkdir()
    reference_sha256 = "d" * 64
    captured: dict[str, object] = {}

    def generate(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": harness.validation_attestation(workspace),
            "reference_snapshot": {
                "status": "ok",
                "sha256": reference_sha256,
            },
        }

    generator = harness.adapter(
        generation=generate,
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
    )
    with package_asset_lock(harness.layout, 7) as asset_lease:
        disposition = generator.generate(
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

    assert disposition is GenerationDisposition.READY
    assert captured["agent_reference_root"] == reference
    assert captured["agent_reference_sha256"] == reference_sha256
    assert generator.last_reference_snapshot == {
        "status": "ok",
        "sha256": reference_sha256,
    }


def test_generation_revision_reuses_the_first_reference_baseline(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = harness.tmp_path / "revision-candidate"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    live_source = harness.project / "src" / "runtime_marker.py"
    live_source.parent.mkdir(parents=True)
    live_source.write_text("RUNTIME_MARKER = 'first'\n")
    first_payload = live_source.read_bytes()
    first_sha256 = sha256(first_payload).hexdigest()

    broker_references: list[tuple[Path, object, str, str, dict[str, str]]] = []
    real_broker = authoring_broker.AuthoringToolBroker

    def recording_broker(**kwargs: object) -> object:
        broker_references.append(
            (
                Path(kwargs["reference_root"]),
                kwargs["reference_sha256"],
                str(kwargs["capability_profile"]),
                str(kwargs["candidate_knowledge_scope_id"]),
                dict(kwargs["candidate_knowledge_baseline"]),
            )
        )
        return real_broker(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(authoring_broker, "AuthoringToolBroker", recording_broker)

    generation_references: list[tuple[Path, object, str]] = []
    builder_payloads: list[bytes] = []

    def generate(**kwargs: object) -> dict[str, object]:
        reference_root = Path(kwargs["agent_reference_root"])
        expected_sha256 = kwargs["agent_reference_sha256"]
        if expected_sha256 is None:
            payload = live_source.read_bytes()
            builder_payloads.append(payload)
            reference_root.mkdir(parents=True)
            (reference_root / "runtime_marker.py").write_bytes(payload)

        snapshot_payload = (reference_root / "runtime_marker.py").read_bytes()
        snapshot_sha256 = sha256(snapshot_payload).hexdigest()
        if expected_sha256 is not None:
            assert snapshot_sha256 == expected_sha256
        generation_references.append((reference_root, expected_sha256, snapshot_sha256))
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": harness.validation_attestation(workspace),
            "reference_snapshot": {
                "status": "ok",
                "sha256": snapshot_sha256,
            },
        }

    generator = harness.adapter(generation=generate)

    def run_once(*, validation_feedback: str | None, claim_epoch: int) -> None:
        with package_asset_lock(harness.layout, 7) as asset_lease:
            disposition = generator.generate(
                GenerationRequest(
                    job=harness.job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                        claim_epoch=claim_epoch,
                    ),
                    workspace=workspace,
                    validation_feedback=validation_feedback,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )
        assert disposition is GenerationDisposition.READY

    run_once(validation_feedback=None, claim_epoch=4)
    live_source.write_text("RUNTIME_MARKER = 'second'\n")
    second_live_sha256 = sha256(live_source.read_bytes()).hexdigest()
    run_once(validation_feedback=harness.validation_feedback, claim_epoch=9)

    first_root = generation_references[0][0]
    assert generation_references == [
        (first_root, None, first_sha256),
        (first_root, first_sha256, first_sha256),
    ]
    assert broker_references == [
        (first_root, None, "fresh_authoring", "job-91", {}),
        (first_root, first_sha256, "validation_revision", "job-91", {}),
    ]
    assert builder_payloads == [first_payload]
    assert second_live_sha256 != first_sha256
    assert (first_root / "runtime_marker.py").read_bytes() == first_payload


def test_fresh_invocations_seal_candidate_knowledge_and_revision_reuses_baseline(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        review_paths,
        "scripts_root",
        lambda: harness.tmp_path / "knowledge-scripts",
    )
    workspace = harness.tmp_path / "knowledge-baseline-candidate"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    reference = harness.tmp_path / "knowledge-baseline-reference"
    reference.mkdir()
    reference_sha256 = "b" * 64

    old_path = "candidate/principles/earlier.md"
    new_path = "candidate/site-types/forums/current.md"
    review_assets.write_candidate_knowledge(
        old_path,
        "Generic guidance retained from an earlier invocation.",
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    initial = review_snapshots.candidate_knowledge_snapshot(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    broker_baselines: list[dict[str, str]] = []
    real_broker = authoring_broker.AuthoringToolBroker

    def recording_broker(**kwargs: object) -> object:
        broker_baselines.append(dict(kwargs["candidate_knowledge_baseline"]))
        return real_broker(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(authoring_broker, "AuthoringToolBroker", recording_broker)
    generation_calls = 0

    def generate(**_kwargs: object) -> dict[str, object]:
        nonlocal generation_calls
        generation_calls += 1
        if generation_calls == 1:
            review_assets.write_candidate_knowledge(
                new_path,
                "Generic guidance proposed by the current invocation.",
                apex_domain_id=10,
                candidate_scope_id="job-91",
            )
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": harness.validation_attestation(workspace),
            "reference_snapshot": {
                "status": "ok",
                "sha256": reference_sha256,
            },
        }

    generator = harness.adapter(
        generation=generate,
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
    )

    def run_once(*, validation_feedback: str | None, claim_epoch: int) -> None:
        with package_asset_lock(harness.layout, 7) as asset_lease:
            assert (
                generator.generate(
                    GenerationRequest(
                        job=harness.job(
                            apex_id=10,
                            target_package_id=7,
                            operation=OP_REUSE,
                            claim_epoch=claim_epoch,
                        ),
                        workspace=workspace,
                        validation_feedback=validation_feedback,
                        authoring_handoff=asset_lease.authoring_handoff(),
                    )
                )
                is GenerationDisposition.READY
            )

    run_once(validation_feedback=None, claim_epoch=4)
    after_first = review_snapshots.candidate_knowledge_snapshot(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    run_once(validation_feedback=harness.validation_feedback, claim_epoch=5)
    run_once(validation_feedback=None, claim_epoch=6)

    assert set(initial) == {old_path}
    assert set(after_first) == {old_path, new_path}
    assert broker_baselines == [initial, initial, after_first]
    sealed = generator.candidate_knowledge_review_baseline(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    assert sealed is not None
    assert sealed.as_dict() == after_first
    durable = review_snapshots.load_candidate_knowledge_invocation_baseline(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    assert durable == sealed


def test_generation_fails_closed_without_the_pinned_reference_attestation(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "unattested-candidate"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    reference = harness.tmp_path / "unattested-reference"
    reference.mkdir()
    reference_sha256 = "e" * 64
    generator = harness.adapter(
        generation=lambda **_kwargs: {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": harness.validation_attestation(workspace),
        },
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
    )

    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="did not attest the pinned agent reference snapshot",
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


def test_adapter_reuses_round_approved_snapshot_across_generation_revisions(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        review_paths,
        "scripts_root",
        lambda: harness.tmp_path / "knowledge-scripts",
    )
    review_assets.ensure_global_knowledge(
        [("principles/stable.md", "round-start bytes")]
    )
    workspace = harness.tmp_path / "snapshot-candidate"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    observed: list[str] = []
    broker_snapshots: list[review_snapshots.ApprovedKnowledgeSnapshot] = []
    broker_limits: list[int] = []

    class RecordingBroker:
        def __init__(self, **kwargs: object) -> None:
            snapshot = kwargs["approved_knowledge_snapshot"]
            assert isinstance(snapshot, review_snapshots.ApprovedKnowledgeSnapshot)
            broker_snapshots.append(snapshot)
            self.limit = int(kwargs["tool_call_limit"])
            broker_limits.append(self.limit)
            self.binding = str(kwargs["usage_binding"])
            self.ledger_id = f"{len(broker_snapshots):032x}"
            self.sealed = False

        @contextmanager
        def serve(self):
            try:
                yield SimpleNamespace(environment=lambda: {})
            finally:
                self.sealed = True

        def usage_snapshot(self) -> dict[str, object]:
            return {
                "profile": "aichiver-authoring-tool-usage-v1",
                "ledger_id": self.ledger_id,
                "usage_binding": self.binding,
                "state": "sealed" if self.sealed else "active",
                "limit": self.limit,
                "attempted_tool_calls": 0,
                "accepted_tool_calls": 0,
                "completed_tool_calls": 0,
                "failed_tool_calls": 0,
                "in_flight_tool_calls": 0,
                "rejected_tool_calls": 0,
                "response_delivery_failures": 0,
                "exhausted": False,
            }

        def audit_snapshot(self) -> dict[str, object]:
            return {
                "profile": "aichiver-authoring-tool-audit-v4",
                "ledger_id": self.ledger_id,
                "usage_binding": self.binding,
                "state": "sealed" if self.sealed else "active",
                "events": [],
                "closure": {
                    "profile": "aichiver-authoring-closure-audit-v2",
                    "lifetime_state": "sealed" if self.sealed else "active",
                    "state": "open",
                    "events": [],
                },
            }

    monkeypatch.setattr(authoring_broker, "AuthoringToolBroker", RecordingBroker)

    def generate(**kwargs: object) -> dict[str, object]:
        assert kwargs["authoring_mcp_env"] == {}
        assert kwargs["authoring_tool_call_limit"] == broker_limits[-1]
        item = broker_snapshots[-1].get("principles/stable.md")
        assert item is not None
        observed.append(item.payload.decode("utf-8"))
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": harness.validation_attestation(workspace),
        }

    generator = harness.adapter(
        generation=generate,
        approved_knowledge_snapshot=None,
    )

    def run_once(adapter: AgentWorkflowGenerator) -> None:
        with package_asset_lock(harness.layout, 7) as asset_lease:
            disposition = adapter.generate(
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
        assert disposition is GenerationDisposition.READY

    run_once(generator)
    review_promotion.write_reviewed_global_knowledge(
        "principles/stable.md",
        "promoted between revisions",
        expected_approved_sha256=review_promotion.approved_knowledge_sha256(
            "principles/stable.md"
        ),
    )
    run_once(generator)
    run_once(
        harness.adapter(
            generation=generate,
            approved_knowledge_snapshot=None,
        )
    )

    assert observed == [
        "round-start bytes",
        "round-start bytes",
        "promoted between revisions",
    ]
    assert broker_snapshots[0] is broker_snapshots[1]
    assert broker_snapshots[2] is not broker_snapshots[1]
    assert len(generator.generation_metrics_history) == 2
    first_usage = generator.generation_metrics_history[0]["authoring_tool_usage"]
    second_usage = generator.generation_metrics_history[1]["authoring_tool_usage"]
    assert first_usage["state"] == second_usage["state"] == "sealed"
    assert first_usage["ledger_id"] != second_usage["ledger_id"]
    assert first_usage["usage_binding"] != second_usage["usage_binding"]
    assert (
        generator.generation_metrics_history[0]["run_id"]
        != first_usage["usage_binding"]
    )
    assert (
        generator.generation_metrics_history[0]["generation_invocation_id"]
        == first_usage["usage_binding"]
    )
    latest = generator.last_generation_metrics
    history_latest = generator.generation_metrics_history[-1]
    assert latest is not None
    assert latest is not history_latest
    assert latest["authoring_tool_usage"] is not history_latest["authoring_tool_usage"]
    assert latest["authoring_tool_audit"] is not history_latest["authoring_tool_audit"]
    latest["authoring_tool_usage"]["state"] = "mutated"  # type: ignore[index]
    assert history_latest["authoring_tool_usage"]["state"] == "sealed"  # type: ignore[index]
    history_latest["authoring_tool_audit"]["events"].append(  # type: ignore[index,union-attr]
        {"sequence": "mutated"}
    )
    assert latest["authoring_tool_audit"]["events"] == []  # type: ignore[index]
