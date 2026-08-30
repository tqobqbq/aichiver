from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from aichiver.db.enums import LlmOperation, LlmState
from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalIdentity,
    KnowledgeProposalRound,
)
from aichiver.site_ai.workflow.runner.cleanup import _CleanupOperations
from aichiver.site_ai.workflow.runner.generation import _GenerationOperations
from aichiver.site_ai.workflow.runner.models import GenerationDisposition
from aichiver.site_ai.workflow.state import ClaimLease, ClaimToken, JobSnapshot

from tests.unit.site_ai.workflow.runner.support import _Heartbeat


COMMIT_A = "a" * 40
COMMIT_B = "b" * 40


def _job(*, state: LlmState, epoch: int, commit: str | None) -> JobSnapshot:
    return JobSnapshot(
        job_id=7,
        apex_domain_id=11,
        target_package_id=9,
        operation=LlmOperation.CHANGE,
        state=state,
        review_instruction=None,
        candidate_commit_oid=commit,
        claim_owner="runner",
        claim_epoch=epoch,
        claim_expires_at=datetime(2026, 8, 24, tzinfo=UTC),
    )


class _AssetLease:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def validate(self) -> None:
        self.events.append("asset")

    def authoring_handoff(self) -> object:
        return object()


def test_ready_workspace_is_committed_by_runner_before_db_candidate_cas(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    job = _job(state=LlmState.VALIDATING, epoch=4, commit=COMMIT_A)
    token = ClaimToken(job.job_id, "runner", job.claim_epoch)
    workspace = tmp_path / "work"
    proposal = tmp_path / "proposal"
    workspace.mkdir()
    proposal.mkdir()

    class Generator:
        def generate(self, request):
            assert request.workspace == workspace
            assert not hasattr(request, "base_commit_oid")
            request.workspace.joinpath("router.py").write_text(
                "changed\n",
                encoding="utf-8",
            )
            events.append("generate")
            return GenerationDisposition.READY

    class Repository:
        def candidate_commit(self, _job_id, _epoch):
            return COMMIT_A

        def commit_candidate(self, **kwargs):
            assert kwargs == {
                "package_id": 9,
                "job_id": 7,
                "claim_epoch": 4,
                "expected_current": COMMIT_A,
                "base_commit": COMMIT_A,
            }
            events.append("git")
            return SimpleNamespace(commit_oid=COMMIT_B)

    class Proposals:
        def bind_candidate(self, identity, *, expected_commit_oid):
            assert identity.candidate_commit_oid == COMMIT_B
            assert expected_commit_oid == COMMIT_A
            events.append("proposal")

    class Store:
        def fence_runtime_change(self, observed_token):
            assert observed_token == token
            events.append("fence")

        def replace_validating_candidate(
            self,
            observed_token,
            *,
            expected_commit_oid,
            replacement_commit_oid,
        ):
            assert observed_token == token
            assert expected_commit_oid == COMMIT_A
            assert replacement_commit_oid == COMMIT_B
            events.append("db")
            return replace(job, candidate_commit_oid=COMMIT_B)

    runner = SimpleNamespace(
        generator=Generator(),
        repository=Repository(),
        knowledge_proposals=Proposals(),
        _package_coordination=lambda _package_id: SimpleNamespace(
            current_commit_oid=COMMIT_A
        ),
        _write=lambda operation: operation(Store()),
        _validate_candidate_commit=lambda *_args, **_kwargs: False,
        _complete_validation=lambda **_kwargs: events.append("validated"),
    )

    _GenerationOperations._run_generation_loop(
        runner,
        job=job,
        token=token,
        heartbeat=_Heartbeat(),
        asset_lease=_AssetLease(events),
        workspace=workspace,
        proposal_round=KnowledgeProposalRound(7, 11, 4),
        proposal_workspace=proposal,
        proposal_bound_commit=COMMIT_A,
        base_commit=COMMIT_A,
        feedback="{}",
    )

    assert events == [
        "generate",
        "asset",
        "git",
        "proposal",
        "fence",
        "db",
        "validated",
    ]


def test_takeover_adopts_bound_commit_then_removes_prior_claim_assets(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    job = _job(state=LlmState.VALIDATING, epoch=4, commit=COMMIT_B)
    token = ClaimToken(job.job_id, "runner", job.claim_epoch)
    bound = KnowledgeProposalIdentity(7, 11, COMMIT_B, 3)
    workspace = tmp_path / "proposal"
    workspace.mkdir()

    class Proposals:
        def bound_identity(self, _job_id):
            return bound

        def has_bound(self, identity):
            assert identity == bound
            return "draft"

        def adopt_bound(self, identity, *, before_epoch):
            assert identity == KnowledgeProposalIdentity(7, 11, COMMIT_B, 4)
            assert before_epoch == 4
            events.append("adopt")
            return SimpleNamespace(state="draft", workspace=workspace)

    class Repository:
        def require_commit(self, commit):
            assert commit == COMMIT_B
            return commit

        def candidate_commit(self, _job_id, epoch):
            return COMMIT_B if epoch == 3 else None

        def retain_candidate(self, **kwargs):
            assert kwargs["claim_epoch"] == 4
            assert kwargs["commit_oid"] == COMMIT_B
            events.append("retain")

    runner = SimpleNamespace(
        knowledge_proposals=Proposals(),
        repository=Repository(),
        _package_coordination=lambda _package_id: SimpleNamespace(
            current_commit_oid=COMMIT_A
        ),
        _write=lambda operation: operation(
            SimpleNamespace(fence_runtime_change=lambda _token: events.append("fence"))
        ),
        _discard_prior_claim_assets=lambda *_args, **_kwargs: events.append("cleanup"),
    )

    recovered, state, observed_workspace, commit = (
        _GenerationOperations._prepare_claim_proposal(
            runner,
            ClaimLease(token, 3, job),
            proposal_round=KnowledgeProposalRound(7, 11, 4),
        )
    )

    assert recovered == job
    assert (state, observed_workspace, commit) == ("draft", workspace, COMMIT_B)
    assert events == ["fence", "retain", "adopt", "cleanup"]


def test_validation_success_retains_best_then_seals_before_review_cas() -> None:
    events: list[str] = []
    token = ClaimToken(7, "runner", 4)
    proposal_round = KnowledgeProposalRound(7, 11, 4)

    runner = SimpleNamespace(
        repository=SimpleNamespace(
            candidate_commit=lambda *_args, **_kwargs: None,
            retain_best=lambda **_kwargs: events.append("best"),
        ),
        knowledge_proposals=SimpleNamespace(
            seal=lambda identity: events.append(
                f"seal:{identity.candidate_commit_oid}"
            )
        ),
        _write=lambda operation: operation(
            SimpleNamespace(
                mark_awaiting_review=lambda *_args: events.append("review")
            )
        ),
    )
    heartbeat = _Heartbeat()

    _GenerationOperations._complete_validation(
        runner,
        token=token,
        commit_oid=COMMIT_B,
        proposal_round=proposal_round,
        heartbeat=heartbeat,
    )

    assert events == ["best", f"seal:{COMMIT_B}", "review"]


def test_terminal_cleanup_uses_claim_refs_after_db_candidate_is_cleared() -> None:
    events: list[str] = []
    job = _job(state=LlmState.ABORTING, epoch=5, commit=None)

    class Repository:
        layout = SimpleNamespace(discard_package_resources=lambda _package_id: None)

        def job_claim_refs(self, job_id):
            assert job_id == 7
            return (
                ("refs/jobs/7/3/current", COMMIT_A),
                ("refs/jobs/7/4/current", COMMIT_B),
            )

        def delete_revision(self, package_id, commit):
            events.append(f"revision:{package_id}:{commit}")

        def delete_job_claim_refs(self, job_id):
            events.append(f"refs:{job_id}")

    runner = SimpleNamespace(
        repository=Repository(),
        exports=SimpleNamespace(
            discard=lambda *, package_id, commit_oid: events.append(
                f"export:{package_id}:{commit_oid}"
            )
        ),
        workspaces=SimpleNamespace(
            discard_job=lambda job_id: events.append(f"workspace:{job_id}")
        ),
        knowledge_proposals=SimpleNamespace(
            discard_job=lambda job_id: events.append(f"proposal:{job_id}")
        ),
        _read=lambda operation: operation(
            SimpleNamespace(
                lock_package_coordination=lambda _package_id: SimpleNamespace(
                    current_commit_oid=COMMIT_A
                )
            )
        ),
    )

    _CleanupOperations._cleanup_terminal_assets(runner, job)

    assert events == [
        f"export:9:{COMMIT_B}",
        f"revision:9:{COMMIT_B}",
        "refs:7",
        "workspace:7",
        "proposal:7",
    ]
