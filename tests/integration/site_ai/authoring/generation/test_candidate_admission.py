from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.generation.errors import (
    AgentWorkflowAdapterError,
)
from aichiver.site_ai.authoring.review.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
)
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.tree import PackageTree
from aichiver.site_ai.workflow.runner import GenerationDisposition, GenerationRequest
from aichiver.site_ai.workflow.state import OP_REUSE


@pytest.mark.parametrize(
    "case",
    (
        "missing",
        "not_mapping",
        "empty",
        "failed_status",
        "empty_digest",
        "non_hex_digest",
        "mismatched_digest",
    ),
)
def test_candidate_ready_requires_a_valid_static_validation_attestation(
    harness: SimpleNamespace,
    case: str,
) -> None:
    workspace = harness.tmp_path / f"invalid-validation-{case}"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    invalid_validation: object
    if case == "not_mapping":
        invalid_validation = "invalid"
    elif case == "empty":
        invalid_validation = {}
    elif case == "failed_status":
        invalid_validation = {
            "status": "failed",
            "candidate_digest": PackageTree.capture(workspace).digest,
        }
    elif case == "empty_digest":
        invalid_validation = {"status": "ok", "candidate_digest": ""}
    elif case == "mismatched_digest":
        actual_digest = PackageTree.capture(workspace).digest
        invalid_validation = {
            "status": "ok",
            "candidate_digest": ("a" * 64 if actual_digest != "a" * 64 else "b" * 64),
        }
    else:
        invalid_validation = {"status": "ok", "candidate_digest": "G" * 64}

    def generate(**_kwargs: object) -> dict[str, object]:
        result: dict[str, object] = {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
        }
        if case != "missing":
            result["validation"] = invalid_validation
        return result

    generator = harness.adapter(generation=generate)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match=(
                "changed after static validation"
                if case == "mismatched_digest"
                else "invalid validation attestation"
            ),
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


@pytest.mark.parametrize(
    "case",
    ("missing", "digest_mismatch", "failed_audit", "extra_key"),
)
def test_candidate_ready_requires_digest_bound_visibility_attestation(
    harness: SimpleNamespace,
    case: str,
) -> None:
    workspace = harness.tmp_path / f"invalid-visibility-{case}"
    workspace.mkdir()
    for entry in harness.package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    validation = deepcopy(harness.validation_attestation(workspace))
    if case == "missing":
        del validation[CANDIDATE_VISIBILITY_ATTESTATION_KEY]
    else:
        attestation = validation[CANDIDATE_VISIBILITY_ATTESTATION_KEY]
        assert isinstance(attestation, dict)
        if case == "digest_mismatch":
            attestation["candidate_digest"] = "0" * 64
        elif case == "failed_audit":
            audit = attestation["audit"]
            assert isinstance(audit, dict)
            audit["passed"] = False
        else:
            attestation["unexpected"] = True

    generator = harness.adapter(
        generation=lambda **_kwargs: {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": validation,
        }
    )
    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="invalid visibility attestation",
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
    assert generator.last_audited_candidate is None
    assert generator.last_candidate_visibility_attestation is None


def test_refusal_retains_only_host_validated_visibility_audited_draft(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "validated-refusal"
    workspace.mkdir()
    for entry in harness.package_tree("validated-refusal").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    def generation(**kwargs: object) -> dict[str, object]:
        assert (
            harness.validate_draft_through_broker(
                kwargs["authoring_mcp_env"]  # type: ignore[arg-type]
            )["status"]
            == "ok"
        )
        return {"status": "refused", "reason": "cannot prove completeness"}

    generator = harness.adapter(generation=generation)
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

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is not None
    assert generator.last_audited_digest == PackageTree.capture(workspace).digest
    assert generator.last_candidate_visibility_attestation is not None


def test_refusal_without_broker_validation_is_not_retained(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "unvalidated-refusal"
    workspace.mkdir()
    for entry in harness.package_tree("unvalidated-refusal").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    generator = harness.adapter(
        generation=lambda **_kwargs: {
            "status": "refused",
            "reason": "cannot prove completeness",
        }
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

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is None


def test_later_refusal_retains_prior_draft_without_relabeling_its_generation(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "prior-audit-refusal"
    workspace.mkdir()
    for entry in harness.package_tree("prior-audit-refusal").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    calls = 0

    def generation(**_kwargs: object) -> dict[str, object]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "status": "candidate_ready",
                "candidate_dir": str(workspace),
                "validation": harness.validation_attestation(workspace),
            }
        return {"status": "refused", "reason": "cannot prove completeness"}

    generator = harness.adapter(generation=generation)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        request = GenerationRequest(
            job=harness.job(
                apex_id=10,
                target_package_id=7,
                operation=OP_REUSE,
            ),
            workspace=workspace,
            validation_feedback=None,
            authoring_handoff=asset_lease.authoring_handoff(),
        )
        assert generator.generate(request) is GenerationDisposition.READY
        prior_tree = generator.last_audited_candidate
        prior_attestation = generator.last_candidate_visibility_attestation
        assert generator.last_audited_candidate_generation == 1

        assert generator.generate(request) is GenerationDisposition.STOP

    assert generator.last_audited_candidate is prior_tree
    assert generator.last_candidate_visibility_attestation is prior_attestation
    assert generator.last_audited_candidate_generation == 1


def test_refusal_after_validated_tree_change_is_not_retained(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "changed-refusal"
    workspace.mkdir()
    for entry in harness.package_tree("before").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    def generation(**kwargs: object) -> dict[str, object]:
        assert (
            harness.validate_draft_through_broker(
                kwargs["authoring_mcp_env"]  # type: ignore[arg-type]
            )["status"]
            == "ok"
        )
        (workspace / "router.py").write_text(
            "def route(ctx, url):\n    return 'changed'\n",
            encoding="utf-8",
        )
        return {"status": "refused", "reason": "changed after validation"}

    generator = harness.adapter(generation=generation)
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

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is None


def test_refusal_with_visibility_leak_is_not_retained(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "leaking-refusal"
    workspace.mkdir()
    for entry in harness.package_tree("safe").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    secret = "postgresql://refusal-secret@example.invalid/db"
    with harness.maker() as db:
        monkey_url = str(db.get_bind().url)

    def generation(**kwargs: object) -> dict[str, object]:
        (workspace / "router.py").write_text(
            f"# {monkey_url}\ndef route(ctx, url):\n    return object()\n",
            encoding="utf-8",
        )
        assert (
            harness.validate_draft_through_broker(
                kwargs["authoring_mcp_env"]  # type: ignore[arg-type]
            )["status"]
            == "ok"
        )
        return {"status": "refused", "reason": secret}

    generator = harness.adapter(generation=generation)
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

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is None
