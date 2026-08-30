from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.generation import workflow_adapter
from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.authoring.generation.workflow_adapter import (
    AgentWorkflowGenerator,
)
from aichiver.site_ai.authoring.generation.workflow_inputs import AuthoringInputs
from aichiver.site_ai.authoring.generation.workflow_invocation import _claim_validator
from aichiver.site_ai.workflow.feedback import dumps_summary, fallback_summary
from aichiver.site_ai.workflow.runner import (
    GenerationDisposition,
    GenerationRequest,
)
from aichiver.site_ai.workflow.state import (
    OP_REUSE,
    STATE_GENERATING,
    STATE_VALIDATING,
    JobSnapshot,
)


class _Invocations:
    def __init__(self, payloads: list[dict[str, object]]) -> None:
        self._payloads = iter(payloads)
        self.calls: list[dict[str, object]] = []

    def invoke(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(dict(kwargs))
        return SimpleNamespace(payload=next(self._payloads))


def _job(*, candidate_commit_oid: str | None = None) -> JobSnapshot:
    return JobSnapshot(
        job_id=91,
        apex_domain_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        state=(
            STATE_VALIDATING
            if candidate_commit_oid is not None
            else STATE_GENERATING
        ),
        review_instruction=None,
        candidate_commit_oid=candidate_commit_oid,
        claim_owner="worker",
        claim_epoch=4,
        claim_expires_at=None,
    )


def _request(
    workspace: Path,
    *,
    job: JobSnapshot,
    knowledge_proposal_workspace: Path,
    validation_feedback: str | None = None,
) -> GenerationRequest:
    return GenerationRequest(
        job=job,
        workspace=workspace,
        knowledge_proposal_workspace=knowledge_proposal_workspace,
        validation_feedback=validation_feedback,
        authoring_handoff=object(),  # type: ignore[arg-type]
    )


def _generator(
    tmp_path: Path,
) -> AgentWorkflowGenerator:
    repo_root = tmp_path / "repository-source"
    source = repo_root / "src"
    approved = tmp_path / "approved-knowledge"
    packfiles = tmp_path / "packfiles"
    for path in (source, approved, packfiles):
        path.mkdir(parents=True, exist_ok=True)

    exports = SimpleNamespace()
    capabilities = DirectAuthoringCapabilities(
        application_dsn="postgresql+psycopg://author:secret@db.invalid/aichiver",
        artifact_packfile_root=packfiles,
        approved_knowledge_root=approved,
        source_read_paths=(source,),
    )
    generator = AgentWorkflowGenerator(
        session_scope=lambda: pytest.fail("database session should be stubbed"),
        exports=exports,  # type: ignore[arg-type]
        selection_root=tmp_path / "target-selection",
        run_root=tmp_path / "authoring-runs",
        repo_root=repo_root,
        authoring_cgroup_root=tmp_path / "cgroup",
        direct_capabilities=capabilities,
    )
    return generator


def _stub_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        workflow_adapter,
        "load_authoring_inputs",
        lambda *_args: AuthoringInputs(
            apex=SimpleNamespace(id=10, apex_hostname="target.example"),
            model_context={"subject_term": "stable subject"},
        ),
    )


def _ready_payload(workspace: Path) -> dict[str, object]:
    return {
        "status": "candidate_ready",
        "candidate_dir": str(workspace),
        "validation": {"status": "ok"},
    }


def test_same_claim_reuses_runner_provided_workspaces_across_repair(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first_commit = "1" * 40
    second_commit = "2" * 40
    candidate = tmp_path / "candidate"
    proposal = tmp_path / "knowledge-proposal"
    candidate.mkdir()
    proposal.mkdir()
    generator = _generator(tmp_path)
    invocations = _Invocations(
        [
            _ready_payload(candidate),
            _ready_payload(candidate),
            _ready_payload(candidate),
        ]
    )
    generator._invocations = invocations  # type: ignore[assignment]
    _stub_inputs(monkeypatch)

    initial_job = _job()
    with generator.generation_conversation(
        initial_job,
        knowledge_proposal_workspace=proposal.resolve(),
    ):
        assert generator.generate(
            _request(
                candidate,
                job=initial_job,
                knowledge_proposal_workspace=proposal.resolve(),
            )
        ) is GenerationDisposition.READY
        repair_job = replace(
            initial_job,
            state=STATE_VALIDATING,
            candidate_commit_oid=first_commit,
        )
        assert generator.generate(
            _request(
                candidate,
                job=repair_job,
                knowledge_proposal_workspace=proposal.resolve(),
                validation_feedback=dumps_summary(fallback_summary()),
            )
        ) is GenerationDisposition.READY
        second_repair_job = replace(
            repair_job,
            candidate_commit_oid=second_commit,
        )
        assert generator.generate(
            _request(
                candidate,
                job=second_repair_job,
                knowledge_proposal_workspace=proposal.resolve(),
                validation_feedback=dumps_summary(fallback_summary()),
            )
        ) is GenerationDisposition.READY

    proposal_workspaces = [
        call["knowledge_proposal_workspace"] for call in invocations.calls
    ]
    assert proposal_workspaces == [proposal.resolve()] * 3
    assert not hasattr(generator, "_repository")
    assert not hasattr(generator, "last_candidate_commit_oid")
    assert not hasattr(generator, "last_candidate_digest")


def test_generator_requires_a_prepared_proposal_workspace(tmp_path: Path) -> None:
    generator = _generator(tmp_path)

    with pytest.raises(
        workflow_adapter.AgentWorkflowAdapterError,
        match="proposal workspace is unavailable",
    ):
        with generator.generation_conversation(
            _job(),
            knowledge_proposal_workspace=tmp_path / "missing-proposal",
        ):
            pytest.fail("unavailable proposal workspace was accepted")


def test_refusal_returns_stop_without_source_side_effects(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    proposal = tmp_path / "knowledge-proposal"
    candidate.mkdir()
    proposal.mkdir()
    generator = _generator(tmp_path)
    generator._invocations = _Invocations(  # type: ignore[assignment]
        [{"status": "refused", "reason": "insufficient evidence"}]
    )
    _stub_inputs(monkeypatch)

    disposition = generator.generate(
        _request(
            candidate,
            job=_job(),
            knowledge_proposal_workspace=proposal.resolve(),
        )
    )

    assert disposition is GenerationDisposition.STOP
    assert not hasattr(generator, "_repository")


def test_candidate_contract_validation_returns_facts_not_revision_identity(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "router.py").write_text(
        "def route(ctx, url):\n    return object()\n",
        encoding="utf-8",
    )
    (candidate / "lifecycle.py").write_text(
        "def prepare(ctx):\n    return None\n\n"
        "def trial(ctx):\n    return None\n",
        encoding="utf-8",
    )

    result = _claim_validator(candidate.resolve())(candidate)

    assert result == {"status": "ok", "files": 2, "python_files": 2}
    assert not {"digest", "tree", "tree_oid", "candidate_digest"} & set(result)
