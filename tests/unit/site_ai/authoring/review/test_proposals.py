from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

import aichiver.site_ai.authoring.review.proposals as proposals_module
from aichiver.site_ai.authoring.review.proposals import (
    KnowledgePromotionRequest,
    KnowledgeProposalConflict,
    KnowledgeProposalStore,
    PROPOSAL_PROFILE,
)
from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalError,
    KnowledgeProposalIdentity,
    KnowledgeProposalRound,
)


COMMIT = "candidate-commit-1"


def _store(tmp_path: Path) -> KnowledgeProposalStore:
    return KnowledgeProposalStore(
        tmp_path / "state" / "knowledge-proposals",
        approved_root=tmp_path / "approved-knowledge",
    )


def _approved_sha256(store: KnowledgeProposalStore, relative: str) -> str | None:
    target = store.approved_root / relative
    if not target.exists():
        return None
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _round(*, epoch: int = 4) -> KnowledgeProposalRound:
    return KnowledgeProposalRound(job_id=17, apex_domain_id=23, review_epoch=epoch)


def _identity(*, epoch: int = 4, commit: str = COMMIT) -> KnowledgeProposalIdentity:
    return _round(epoch=epoch).bind(commit)


def _write_topic(workspace: Path, content: str = "# Stable principle\n") -> Path:
    topic = workspace / "principles" / "stable.md"
    topic.parent.mkdir(parents=True, exist_ok=True)
    topic.write_text(content, encoding="utf-8")
    return topic


def _sealed_store(tmp_path: Path) -> tuple[KnowledgeProposalStore, object]:
    store = _store(tmp_path)
    _write_topic(store.prepare(_round()))
    store.bind_candidate(_identity(), expected_commit_oid=None)
    return store, store.seal(_identity(), captured_at="2026-08-24T00:00:00+00:00")


def test_same_claim_reuses_one_workspace_and_next_epoch_sees_nothing(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    first = store.prepare(_round())
    _write_topic(first)

    assert store.prepare(_round()) == first
    assert (first / "principles" / "stable.md").is_file()

    next_workspace = store.prepare(_round(epoch=5))
    assert next_workspace != first
    assert list(next_workspace.iterdir()) == []
    assert (first / "principles" / "stable.md").is_file()


def test_next_claim_never_exposes_a_sealed_previous_round(tmp_path: Path) -> None:
    store, proposal = _sealed_store(tmp_path)

    next_workspace = store.prepare(_round(epoch=5))

    assert proposal.manifest_path.exists()
    assert list(next_workspace.iterdir()) == []


def test_seal_binds_job_apex_commit_epoch_and_exact_utf8_files(tmp_path: Path) -> None:
    store, proposal = _sealed_store(tmp_path)

    assert proposal.identity == _identity()
    assert proposal.manifest_path.parent.name == "epoch-4"
    assert proposal.manifest_path.parent.parent.name == "job-17"
    assert [(topic.path, topic.payload) for topic in proposal.topics] == [
        ("principles/stable.md", b"# Stable principle\n")
    ]
    manifest = json.loads(proposal.manifest_path.read_text(encoding="utf-8"))
    assert manifest == {
        "profile": PROPOSAL_PROFILE,
        "captured_at": "2026-08-24T00:00:00+00:00",
        "job_id": 17,
        "apex_domain_id": 23,
        "candidate_commit_oid": COMMIT,
        "review_epoch": 4,
        "adopted_from_epoch": None,
        "topics": [
            {
                "path": "principles/stable.md",
                "bytes": len(b"# Stable principle\n"),
                "sha256": hashlib.sha256(b"# Stable principle\n").hexdigest(),
            }
        ],
    }
    assert not store.prepare.__self__._draft_round(_round()).exists()


def test_seal_is_idempotent_only_for_the_exact_bound_identity(tmp_path: Path) -> None:
    store, proposal = _sealed_store(tmp_path)

    assert store.seal(_identity()).manifest_sha256 == proposal.manifest_sha256
    with pytest.raises(KnowledgeProposalConflict, match="identity"):
        store.load(_identity(commit="different-commit"))


def test_empty_delta_is_still_sealed_with_exact_identity(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.prepare(_round())
    store.bind_candidate(_identity(), expected_commit_oid=None)

    proposal = store.seal(_identity())

    assert proposal.identity == _identity()
    assert proposal.topics == ()


def test_first_binding_recovers_pointer_written_before_draft_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    _write_topic(store.prepare(_round()))
    draft_manifest = store._draft_round(_round()) / "manifest.json"
    original_replace = proposals_module._atomic_replace
    crashed = False

    def fail_manifest_once(path: Path, payload: bytes) -> None:
        nonlocal crashed
        if path == draft_manifest and not crashed:
            crashed = True
            raise OSError("power loss after binding pointer")
        original_replace(path, payload)

    monkeypatch.setattr(proposals_module, "_atomic_replace", fail_manifest_once)

    with pytest.raises(OSError, match="binding pointer"):
        store.bind_candidate(_identity(), expected_commit_oid=None)

    assert store.bound_identity(17) == _identity()
    assert store.has_bound(_identity()) == "draft"


def test_rebinding_recovers_manifest_written_before_pointer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    _write_topic(store.prepare(_round()))
    first = _identity(commit="first-commit")
    second = _identity(commit="second-commit")
    store.bind_candidate(first, expected_commit_oid=None)
    binding_pointer = store._binding_path(first.job_id)
    original_replace = proposals_module._atomic_replace
    crashed = False

    def fail_pointer_once(path: Path, payload: bytes) -> None:
        nonlocal crashed
        if path == binding_pointer and not crashed:
            crashed = True
            raise OSError("power loss before binding pointer CAS")
        original_replace(path, payload)

    monkeypatch.setattr(proposals_module, "_atomic_replace", fail_pointer_once)

    with pytest.raises(OSError, match="pointer CAS"):
        store.bind_candidate(second, expected_commit_oid=first.candidate_commit_oid)

    assert store.bound_identity(17) == second
    assert store.has_bound(second) == "draft"


def test_adoption_recovers_staged_manifest_before_pointer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    _write_topic(store.prepare(_round()))
    source = _identity()
    target = _identity(epoch=6)
    store.bind_candidate(source, expected_commit_oid=None)
    binding_pointer = store._binding_path(source.job_id)
    original_replace = proposals_module._atomic_replace
    crashed = False

    def fail_pointer_once(path: Path, payload: bytes) -> None:
        nonlocal crashed
        if path == binding_pointer and not crashed:
            crashed = True
            raise OSError("power loss during adoption pointer CAS")
        original_replace(path, payload)

    monkeypatch.setattr(proposals_module, "_atomic_replace", fail_pointer_once)

    with pytest.raises(OSError, match="adoption pointer CAS"):
        store.adopt_bound(target, before_epoch=target.review_epoch)

    assert store.bound_identity(source.job_id) == target
    assert store.has_bound(target) == "draft"
    assert not store._draft_round(source.round).exists()


def test_adoption_recovers_pointer_written_before_directory_move(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    _write_topic(store.prepare(_round()))
    source = _identity()
    target = _identity(epoch=6)
    store.bind_candidate(source, expected_commit_oid=None)
    original_move = proposals_module._move_adopted_round
    crashed = False

    def fail_move_once(source_path: Path, target_path: Path) -> None:
        nonlocal crashed
        if not crashed:
            crashed = True
            raise OSError("power loss before adopted directory move")
        original_move(source_path, target_path)

    monkeypatch.setattr(proposals_module, "_move_adopted_round", fail_move_once)

    with pytest.raises(OSError, match="directory move"):
        store.adopt_bound(target, before_epoch=target.review_epoch)

    assert store.bound_identity(source.job_id) == target
    assert store.has_bound(target) == "draft"
    assert not store._draft_round(source.round).exists()


def test_seal_retry_removes_draft_left_after_final_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _store(tmp_path)
    _write_topic(store.prepare(_round()))
    identity = _identity()
    store.bind_candidate(identity, expected_commit_oid=None)
    draft = store._draft_round(identity.round)
    original_remove = proposals_module._remove_tree_durable
    crashed = False

    def fail_draft_remove_once(path: Path) -> None:
        nonlocal crashed
        if path == draft and not crashed:
            crashed = True
            raise OSError("power loss after sealed publish")
        original_remove(path)

    monkeypatch.setattr(
        proposals_module,
        "_remove_tree_durable",
        fail_draft_remove_once,
    )

    with pytest.raises(OSError, match="sealed publish"):
        store.seal(identity, captured_at="2026-08-24T00:00:00+00:00")

    proposal = store.seal(identity)
    assert proposal.identity == identity
    assert not draft.exists()


@pytest.mark.parametrize(
    ("relative", "payload", "message"),
    [
        ("uncategorized.md", b"content", "must use"),
        ("principles/data.txt", b"content", "path is invalid"),
        ("principles/empty.md", b"", "must not be empty"),
        ("principles/binary.md", b"\xff", "must be UTF-8"),
    ],
)
def test_seal_rejects_unsafe_or_non_reusable_files(
    tmp_path: Path,
    relative: str,
    payload: bytes,
    message: str,
) -> None:
    store = _store(tmp_path)
    workspace = store.prepare(_round())
    target = workspace / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    store.bind_candidate(_identity(), expected_commit_oid=None)

    with pytest.raises(KnowledgeProposalError, match=message):
        store.seal(_identity())


def test_seal_rejects_symlinks_and_topic_budget(tmp_path: Path) -> None:
    store = _store(tmp_path)
    workspace = store.prepare(_round())
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    link = workspace / "principles" / "linked.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    store.bind_candidate(_identity(), expected_commit_oid=None)

    with pytest.raises(KnowledgeProposalError, match="plain file"):
        store.seal(_identity())

    link.unlink()
    link.write_bytes(b"x" * (8 * 1024 + 1))
    with pytest.raises(KnowledgeProposalError, match="bounded plain file"):
        store.seal(_identity())


def test_seal_rejects_special_files_without_opening_them_blockingly(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    workspace = store.prepare(_round())
    fifo = workspace / "principles" / "pipe.md"
    fifo.parent.mkdir(parents=True)
    os.mkfifo(fifo)
    store.bind_candidate(_identity(), expected_commit_oid=None)

    with pytest.raises(KnowledgeProposalError, match="bounded plain file"):
        store.seal(_identity())


def test_sealed_file_or_manifest_tampering_fails_closed(tmp_path: Path) -> None:
    store, proposal = _sealed_store(tmp_path)
    topic = proposal.manifest_path.parent / "files" / "principles" / "stable.md"
    topic.write_text("changed", encoding="utf-8")

    with pytest.raises(KnowledgeProposalConflict, match="changed"):
        store.load(
            _identity(),
            expected_manifest_sha256=proposal.manifest_sha256,
        )


class _Snapshot:
    job_id = 17
    apex_domain_id = 23
    candidate_commit_oid = COMMIT
    claim_epoch = 4


class _WorkflowStore:
    def __init__(self, snapshot: object = _Snapshot()) -> None:
        self.snapshot = snapshot
        self.calls: list[tuple[int, str, int]] = []

    def assert_review_fence(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> object:
        self.calls.append((job_id, expected_commit_oid, expected_review_epoch))
        return self.snapshot


def _promotion(proposal: object, **changes: object) -> KnowledgePromotionRequest:
    values: dict[str, object] = {
        "identity": proposal.identity,
        "manifest_sha256": proposal.manifest_sha256,
        "candidate_path": proposal.topics[0].path,
        "candidate_sha256": proposal.topics[0].sha256,
        "approved_path": "principles/stable.md",
        "reviewed_content": "# Reviewed stable principle\n",
        "expected_approved_sha256": None,
        "reviewed_generic_attestation": True,
    }
    values.update(changes)
    return KnowledgePromotionRequest(**values)  # type: ignore[arg-type]


def test_service_checks_live_review_identity_before_explicit_promotion(
    tmp_path: Path,
) -> None:
    store, proposal = _sealed_store(tmp_path)
    workflow = _WorkflowStore()

    receipt = store.promote(workflow, _promotion(proposal))

    assert workflow.calls == [(17, COMMIT, 4)]
    assert receipt["approved_sha256"] == _approved_sha256(
        store,
        "principles/stable.md",
    )
    assert (store.approved_root / "principles" / "stable.md").read_text() == (
        "# Reviewed stable principle\n"
    )
    inspected = store.inspect(workflow, _identity())
    assert inspected["topics"][0]["promoted"] is True


def test_service_rejects_stale_apex_even_when_store_fence_returns(tmp_path: Path) -> None:
    store, proposal = _sealed_store(tmp_path)
    stale = type(
        "Snapshot",
        (),
        {
            "job_id": 17,
            "apex_domain_id": 99,
            "candidate_commit_oid": COMMIT,
            "claim_epoch": 4,
        },
    )()

    with pytest.raises(KnowledgeProposalConflict, match="stale"):
        store.promote(
            _WorkflowStore(stale),
            _promotion(proposal),
        )
    assert _approved_sha256(store, "principles/stable.md") is None


def test_promotion_requires_attestation_topic_sha256_and_approved_cas(
    tmp_path: Path,
) -> None:
    store, proposal = _sealed_store(tmp_path)
    workflow = _WorkflowStore()

    with pytest.raises(KnowledgeProposalError, match="attestation"):
        store.promote(
            workflow,
            _promotion(proposal, reviewed_generic_attestation=False),
        )
    with pytest.raises(KnowledgeProposalConflict, match="topic changed"):
        store.promote(
            workflow,
            _promotion(proposal, candidate_sha256="0" * 64),
        )

    approved = store.approved_root / "principles" / "stable.md"
    approved.parent.mkdir(parents=True, exist_ok=True)
    approved.write_text("concurrent", encoding="utf-8")
    with pytest.raises(KnowledgeProposalConflict, match="approved knowledge changed"):
        store.promote(workflow, _promotion(proposal))
    assert approved.read_text(encoding="utf-8") == "concurrent"


@pytest.mark.parametrize("content", [None, 7, b"bytes", "", "   ", "bad\x00text"])
def test_promotion_request_never_coerces_reviewed_content(
    tmp_path: Path,
    content: object,
) -> None:
    _store_instance, proposal = _sealed_store(tmp_path)

    with pytest.raises(KnowledgeProposalError, match="reviewed knowledge"):
        _promotion(proposal, reviewed_content=content)


def test_discard_removes_only_proposals_and_never_approved_knowledge(
    tmp_path: Path,
) -> None:
    store, proposal = _sealed_store(tmp_path)
    approved = store.approved_root / "principles" / "keep.md"
    approved.parent.mkdir(parents=True, exist_ok=True)
    approved.write_text("keep", encoding="utf-8")

    assert store.discard_job(17) == 1
    assert not proposal.manifest_path.exists()
    assert approved.read_text(encoding="utf-8") == "keep"
    assert store.discard_job(17) == 0


def test_promotion_retry_survives_two_crashes_after_approved_cas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, proposal = _sealed_store(tmp_path)
    workflow = _WorkflowStore()
    request = _promotion(proposal)
    original_finalize = proposals_module._finalize_promotion
    original_redurable = proposals_module._redurable_plain_file
    finalize_calls = 0
    redurable: list[Path] = []

    def crash_twice(pending: Path, marker: Path) -> None:
        nonlocal finalize_calls
        finalize_calls += 1
        if finalize_calls == 1:
            raise OSError("power loss before receipt rename")
        if finalize_calls == 2:
            os.replace(pending, marker)
            raise OSError("power loss after receipt rename")
        original_finalize(pending, marker)

    def observe_redurable(path: Path, *, root: Path) -> None:
        redurable.append(path)
        original_redurable(path, root=root)

    monkeypatch.setattr(proposals_module, "_finalize_promotion", crash_twice)
    monkeypatch.setattr(proposals_module, "_redurable_plain_file", observe_redurable)

    with pytest.raises(OSError, match="before receipt"):
        store.promote(workflow, request)
    approved = store.approved_root / request.approved_path
    assert approved.read_text(encoding="utf-8") == request.reviewed_content

    with pytest.raises(OSError, match="after receipt"):
        store.promote(workflow, request)

    workflow.snapshot = object()
    receipt = store.promote(workflow, request)

    assert receipt["approved_sha256"] == hashlib.sha256(
        request.reviewed_content.encode("utf-8")
    ).hexdigest()
    assert approved in redurable
    assert workflow.calls == [(17, COMMIT, 4)]


def test_cleanup_finalizes_committed_promotion_before_discarding_proposal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, proposal = _sealed_store(tmp_path)
    workflow = _WorkflowStore()
    request = _promotion(proposal)

    def crash_after_cas(_pending: Path, _marker: Path) -> None:
        raise OSError("power loss after approved CAS")

    monkeypatch.setattr(
        proposals_module,
        "_finalize_promotion",
        crash_after_cas,
    )
    with pytest.raises(OSError, match="approved CAS"):
        store.promote(workflow, request)

    monkeypatch.undo()
    assert store.discard_job(request.identity.job_id) == 1
    workflow.snapshot = object()

    receipt = store.promote(workflow, request)

    assert receipt["approved_sha256"] == _approved_sha256(
        store,
        request.approved_path,
    )
    assert workflow.calls == [(17, COMMIT, 4)]


def test_cleanup_aborts_journal_when_approved_cas_never_happened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, proposal = _sealed_store(tmp_path)
    workflow = _WorkflowStore()
    request = _promotion(proposal)
    original_replace = proposals_module._atomic_replace

    def fail_approved_replace(path: Path, payload: bytes) -> None:
        if path == store.approved_root / request.approved_path:
            raise OSError("power loss before approved CAS")
        original_replace(path, payload)

    monkeypatch.setattr(proposals_module, "_atomic_replace", fail_approved_replace)
    with pytest.raises(OSError, match="before approved CAS"):
        store.promote(workflow, request)

    monkeypatch.undo()
    assert store.discard_job(request.identity.job_id) == 1
    assert _approved_sha256(store, request.approved_path) is None
    workflow.snapshot = object()
    with pytest.raises(KnowledgeProposalConflict, match="stale"):
        store.promote(workflow, request)


def test_proposal_and_approved_roots_cannot_overlap(tmp_path: Path) -> None:
    with pytest.raises(KnowledgeProposalError, match="disjoint"):
        KnowledgeProposalStore(
            tmp_path / "knowledge",
            approved_root=tmp_path / "knowledge" / "approved",
        )
