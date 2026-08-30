"""Round-scoped knowledge proposals and explicit human promotion.

The model writes only to a claim's draft workspace. Successful validation
seals that workspace into an identity-bound proposal. The sole store changes
approved knowledge only while the workflow review row is locked and only
through a digest compare-and-swap.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol

from aichiver.integer_limits import (
    SIGNED_INT64_MAX,
    validate_signed_int32,
)
from aichiver.site_ai.workflow.proposals import (
    KnowledgeProposalError,
    KnowledgeProposalIdentity,
    KnowledgeProposalRound,
)


PROPOSAL_PROFILE = "aichiver-site-ai-knowledge-proposal-v1"
PROMOTION_PROFILE = "aichiver-site-ai-knowledge-promotion-v1"

MAX_PROPOSAL_TOPICS = 8
MAX_PROPOSAL_TOPIC_BYTES = 8 * 1024
MAX_PROPOSAL_BYTES = 32 * 1024
MAX_PROPOSAL_TREE_ENTRIES = 64
MAX_APPROVED_TOPIC_BYTES = 64 * 1024

_DRAFT_PROFILE = "aichiver-site-ai-knowledge-proposal-draft-v1"
_BINDING_PROFILE = "aichiver-site-ai-knowledge-proposal-binding-v1"
_MANIFEST = "manifest.json"
_FILES = "files"
_MARKERS = "promotions"
_PROMOTION_RECEIPT_KEYS = frozenset(
    {
        "profile",
        "promoted_at",
        "job_id",
        "apex_domain_id",
        "candidate_commit_oid",
        "review_epoch",
        "manifest_sha256",
        "candidate_path",
        "candidate_sha256",
        "approved_path",
        "previous_approved_sha256",
        "approved_sha256",
        "approved_bytes",
        "reviewed_generic_attestation",
    }
)


class KnowledgeProposalConflict(KnowledgeProposalError):
    """The proposal or approved knowledge changed since it was reviewed."""


@dataclass(frozen=True, slots=True)
class KnowledgeProposalTopic:
    path: str
    payload: bytes
    sha256: str

    @property
    def byte_count(self) -> int:
        return len(self.payload)


@dataclass(frozen=True, slots=True)
class KnowledgeProposal:
    identity: KnowledgeProposalIdentity
    manifest_path: Path
    manifest_sha256: str
    captured_at: str
    adopted_from_epoch: int | None
    topics: tuple[KnowledgeProposalTopic, ...]

    @property
    def total_bytes(self) -> int:
        return sum(topic.byte_count for topic in self.topics)


@dataclass(frozen=True, slots=True)
class KnowledgeProposalAdoption:
    state: Literal["draft", "sealed"]
    workspace: Path


@dataclass(frozen=True, slots=True)
class _DraftBinding:
    proposal_round: KnowledgeProposalRound
    candidate_commit_oid: str | None
    adopted_from_epoch: int | None


@dataclass(frozen=True, slots=True)
class _BindingPointer:
    identity: KnowledgeProposalIdentity
    predecessor_epoch: int | None


@dataclass(frozen=True, slots=True)
class KnowledgePromotionRequest:
    identity: KnowledgeProposalIdentity
    manifest_sha256: str
    candidate_path: str
    candidate_sha256: str
    approved_path: str
    reviewed_content: str
    expected_approved_sha256: str | None
    reviewed_generic_attestation: bool

    def __post_init__(self) -> None:
        if type(self.identity) is not KnowledgeProposalIdentity:
            raise KnowledgeProposalError("knowledge proposal identity is invalid")
        _digest(self.manifest_sha256, label="knowledge proposal manifest")
        _topic_relative(self.candidate_path)
        _digest(self.candidate_sha256, label="knowledge proposal topic")
        _approved_relative(self.approved_path)
        if type(self.reviewed_content) is not str:
            raise KnowledgeProposalError("reviewed knowledge must be text")
        try:
            payload = self.reviewed_content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise KnowledgeProposalError("reviewed knowledge must be UTF-8") from exc
        if (
            not self.reviewed_content.strip()
            or "\x00" in self.reviewed_content
            or len(payload) > MAX_PROPOSAL_TOPIC_BYTES
        ):
            raise KnowledgeProposalError(
                "reviewed knowledge must be non-empty and fit the proposal topic budget"
            )
        _optional_digest(
            self.expected_approved_sha256,
            label="expected approved knowledge",
        )
        if type(self.reviewed_generic_attestation) is not bool:
            raise KnowledgeProposalError(
                "generic knowledge review attestation must be boolean"
            )


class ReviewFenceStore(Protocol):
    """Transaction-bound workflow store used by human review operations."""

    def assert_review_fence(
        self,
        job_id: int,
        *,
        expected_commit_oid: str,
        expected_review_epoch: int,
    ) -> object: ...


class KnowledgeProposalStore:
    """The sole filesystem owner for draft, sealed, and approved knowledge."""

    def __init__(self, root: Path, *, approved_root: Path) -> None:
        self.root = _absolute(root)
        self.approved_root = _absolute(approved_root)
        if _overlap(self.root, self.approved_root):
            raise KnowledgeProposalError(
                "knowledge proposals and approved knowledge must use disjoint roots"
            )

    def prepare(self, proposal_round: KnowledgeProposalRound) -> Path:
        """Return the only model-writable workspace for one claim epoch.

        Repeated invocations in the same claim reuse this directory, which is
        what lets Repair refine the same proposals. Other epochs are never
        returned to the model; lifecycle cleanup or explicit adoption owns
        their disposition.
        """

        with self._lock():
            if self._sealed_round(proposal_round).exists():
                raise KnowledgeProposalConflict(
                    "knowledge proposal round is already sealed"
                )
            draft = self._draft_round(proposal_round)
            workspace = draft / _FILES
            if draft.exists():
                _require_plain_directory(draft)
                binding = self._load_draft_binding(draft)
                if binding.proposal_round != proposal_round:
                    raise KnowledgeProposalConflict(
                        "knowledge proposal draft identity changed"
                    )
                _require_plain_directory(workspace)
                return workspace

            _ensure_durable_directory(draft.parent, root=self.root)
            draft.mkdir(mode=0o700)
            workspace.mkdir(mode=0o700)
            _write_new_file(
                draft / _MANIFEST,
                _draft_payload(
                    _DraftBinding(
                        proposal_round=proposal_round,
                        candidate_commit_oid=None,
                        adopted_from_epoch=None,
                    )
                ),
            )
            _sync_directory(draft)
            _sync_directory(draft.parent)
            return workspace

    def bind_candidate(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        expected_commit_oid: str | None,
    ) -> Path:
        """CAS-bind a draft to the candidate entering validation."""

        expected = _optional_commit_oid(expected_commit_oid)
        with self._lock():
            draft = self._draft_round(identity.round)
            binding = self._load_draft_binding(draft)
            if binding.proposal_round != identity.round:
                raise KnowledgeProposalConflict(
                    "knowledge proposal draft identity changed"
                )
            if (
                binding.candidate_commit_oid != identity.candidate_commit_oid
                and binding.candidate_commit_oid != expected
            ):
                raise KnowledgeProposalConflict(
                    "knowledge proposal candidate commit changed"
                )
            current, target = self._next_binding_pointer_locked(
                identity,
                expected_commit_oid=expected,
            )
            if current is None:
                self._write_binding_pointer_locked(target)
            if binding.candidate_commit_oid != identity.candidate_commit_oid:
                _atomic_replace(
                    draft / _MANIFEST,
                    _draft_payload(
                        _DraftBinding(
                            proposal_round=identity.round,
                            candidate_commit_oid=identity.candidate_commit_oid,
                            adopted_from_epoch=binding.adopted_from_epoch,
                        )
                    ),
                )
            if current is not None and current != target:
                self._write_binding_pointer_locked(target)
            return draft / _FILES

    def bound_identity(self, job_id: int) -> KnowledgeProposalIdentity | None:
        """Return the unique durable binding after closing any bind crash gap."""

        validated = validate_signed_int32(
            job_id,
            label="knowledge proposal job id",
        )
        with self._lock():
            pointer = self._load_binding_pointer(validated)
            if pointer is None:
                return None
            return self._recover_binding_pointer_locked(pointer).identity

    def adopt_bound(
        self,
        target: KnowledgeProposalIdentity,
        *,
        before_epoch: int,
    ) -> KnowledgeProposalAdoption | None:
        """Adopt the durable exact binding across one or more lost claims."""

        if (
            isinstance(before_epoch, bool)
            or not isinstance(before_epoch, int)
            or before_epoch != target.review_epoch
        ):
            raise KnowledgeProposalError("knowledge adoption fence is invalid")
        with self._lock():
            pointer = self._load_binding_pointer(target.job_id)
            if pointer is None:
                return None
            if pointer.identity == target:
                pointer = self._recover_binding_pointer_locked(pointer)
                target_states = self._round_states(target.round)
                if len(target_states) > 1:
                    raise KnowledgeProposalConflict(
                        "knowledge proposal round has conflicting states"
                    )
                if target_states:
                    state, path = target_states[0]
                    self._require_pointer_target(pointer, state, path)
                    return KnowledgeProposalAdoption(
                        state=state,
                        workspace=path / _FILES,
                    )
                if pointer.predecessor_epoch is None:
                    return None
                source = KnowledgeProposalIdentity(
                    job_id=target.job_id,
                    apex_domain_id=target.apex_domain_id,
                    candidate_commit_oid=target.candidate_commit_oid,
                    review_epoch=pointer.predecessor_epoch,
                )
                return self._adopt_locked(source, target)
            source = pointer.identity
            if (
                source.job_id != target.job_id
                or source.apex_domain_id != target.apex_domain_id
                or source.candidate_commit_oid != target.candidate_commit_oid
                or source.review_epoch >= before_epoch
            ):
                return None
            if (
                not self._round_states(source.round)
                and not self._round_states(target.round)
                and pointer.predecessor_epoch is not None
            ):
                pointer = self._recover_binding_pointer_locked(pointer)
                source = pointer.identity
                if source == target:
                    states = self._round_states(target.round)
                    if len(states) != 1:
                        raise KnowledgeProposalConflict(
                            "bound knowledge proposal is unavailable"
                        )
                    state, path = states[0]
                    self._require_pointer_target(pointer, state, path)
                    return KnowledgeProposalAdoption(
                        state=state,
                        workspace=path / _FILES,
                    )
            return self._adopt_locked(source, target)

    def has_bound(
        self,
        identity: KnowledgeProposalIdentity,
    ) -> Literal["draft", "sealed"] | None:
        """Return exact filesystem proof for a ref-to-DB recovery fence."""

        with self._lock():
            pointer = self._load_binding_pointer(identity.job_id)
            if pointer is None:
                return None
            pointer = self._recover_binding_pointer_locked(pointer)
            if pointer.identity != identity:
                return None
            states = self._round_states(identity.round)
            if len(states) > 1:
                raise KnowledgeProposalConflict(
                    "knowledge proposal round has conflicting states"
                )
            if not states:
                return None
            state, path = states[0]
            self._require_pointer_target(pointer, state, path)
            return state

    def seal(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        captured_at: str | None = None,
    ) -> KnowledgeProposal:
        """Capture the validated round into an identity-bound plain-file set."""

        with self._lock():
            pointer = self._load_binding_pointer(identity.job_id)
            if pointer is None or pointer.identity != identity:
                raise KnowledgeProposalConflict(
                    "knowledge proposal is not bound to the validated candidate"
                )
            final = self._sealed_round(identity.round)
            if final.exists():
                proposal = self._load_locked(identity)
                draft = self._draft_round(identity.round)
                if _path_exists(draft):
                    binding = self._load_draft_binding(draft)
                    if (
                        binding.proposal_round != identity.round
                        or binding.candidate_commit_oid
                        != identity.candidate_commit_oid
                        or _capture_topics(draft / _FILES) != proposal.topics
                    ):
                        raise KnowledgeProposalConflict(
                            "draft and sealed knowledge proposals disagree"
                        )
                    _remove_tree_durable(draft)
                return proposal

            draft = self._draft_round(identity.round)
            binding = self._load_draft_binding(draft)
            if (
                binding.proposal_round != identity.round
                or binding.candidate_commit_oid != identity.candidate_commit_oid
            ):
                raise KnowledgeProposalConflict(
                    "knowledge proposal draft is not bound to the validated candidate"
                )
            topics = _capture_topics(draft / _FILES)
            timestamp = (
                datetime.now(UTC).isoformat()
                if captured_at is None
                else _nonempty_text(captured_at, label="proposal capture time")
            )
            manifest = _proposal_payload(
                identity,
                captured_at=timestamp,
                adopted_from_epoch=binding.adopted_from_epoch,
                topics=topics,
            )
            _ensure_durable_directory(final.parent, root=self.root)
            temporary = Path(
                tempfile.mkdtemp(prefix=".sealing-", dir=final.parent)
            )
            try:
                os.chmod(temporary, 0o700)
                files = temporary / _FILES
                files.mkdir(mode=0o700)
                for topic in topics:
                    target = files.joinpath(*Path(topic.path).parts)
                    _ensure_plain_directory(target.parent)
                    _write_new_file(target, topic.payload)
                _write_new_file(temporary / _MANIFEST, manifest)
                _sync_tree(temporary)
                os.replace(temporary, final)
                _sync_directory(final.parent)
            finally:
                shutil.rmtree(temporary, ignore_errors=True)
            proposal = self._load_locked(
                identity,
                expected_manifest_sha256=hashlib.sha256(manifest).hexdigest(),
            )
            _remove_tree_durable(draft)
            _prune_empty(draft.parent, stop=self.root / "drafts")
            return proposal

    def reopen(self, identity: KnowledgeProposalIdentity) -> Path:
        """Atomically return an exact sealed proposal to Repair as a draft."""

        with self._lock():
            pointer = self._load_binding_pointer(identity.job_id)
            if pointer is None or pointer.identity != identity:
                raise KnowledgeProposalConflict(
                    "knowledge proposal is not bound to the current candidate"
                )
            states = self._round_states(identity.round)
            if len(states) > 1:
                raise KnowledgeProposalConflict(
                    "knowledge proposal round has conflicting states"
                )
            if not states:
                pointer = self._recover_binding_pointer_locked(pointer)
                states = self._round_states(identity.round)
            if len(states) != 1:
                raise KnowledgeProposalConflict(
                    "bound knowledge proposal is unavailable"
                )
            state, path = states[0]
            if state == "draft":
                self._require_pointer_target(pointer, state, path)
                return path / _FILES

            profile = _manifest_profile(path)
            if profile == PROPOSAL_PROFILE:
                self._require_pointer_target(pointer, "sealed", path)
                proposal = self._load_proposal_root(path)
                _atomic_replace(
                    path / _MANIFEST,
                    _draft_payload(
                        _DraftBinding(
                            proposal_round=identity.round,
                            candidate_commit_oid=identity.candidate_commit_oid,
                            adopted_from_epoch=proposal.adopted_from_epoch,
                        )
                    ),
                )
            elif profile == _DRAFT_PROFILE:
                binding = self._load_draft_binding(path)
                if (
                    not self._draft_matches(binding, identity)
                    or binding.adopted_from_epoch
                    != pointer.predecessor_epoch
                ):
                    raise KnowledgeProposalConflict(
                        "reopened knowledge proposal lineage is stale"
                    )
            else:
                raise KnowledgeProposalError(
                    "knowledge proposal manifest is malformed"
                )

            draft = self._draft_round(identity.round)
            _ensure_durable_directory(draft.parent, root=self.root)
            _move_reopened_round(path, draft)
            self._require_pointer_target(pointer, "draft", draft)
            _prune_empty(path.parent, stop=self.root / "sealed")
            return draft / _FILES

    def load(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        expected_manifest_sha256: str | None = None,
    ) -> KnowledgeProposal:
        with self._lock():
            return self._load_locked(
                identity,
                expected_manifest_sha256=expected_manifest_sha256,
            )

    def inspect(
        self,
        workflow_store: ReviewFenceStore,
        identity: KnowledgeProposalIdentity,
        *,
        expected_manifest_sha256: str | None = None,
    ) -> dict[str, object]:
        with self._lock():
            self._reconcile_promotions_locked(identity.job_id)
        self._assert_live(workflow_store, identity)
        with self._lock():
            proposal = self._load_locked(
                identity,
                expected_manifest_sha256=expected_manifest_sha256,
            )
            with self._approved_lock():
                topics = [
                    {
                        "candidate_path": topic.path,
                        "candidate_sha256": topic.sha256,
                        "content": topic.payload.decode("utf-8"),
                        "suggested_approved_path": topic.path,
                        "expected_approved_sha256": self._approved_state_locked(
                            topic.path
                        ),
                        "promoted": _plain_file_exists(
                            self._promotion_marker(proposal, topic)
                        ),
                    }
                    for topic in proposal.topics
                ]
            return {
                "profile": PROPOSAL_PROFILE,
                "job_id": identity.job_id,
                "apex_domain_id": identity.apex_domain_id,
                "candidate_commit_oid": identity.candidate_commit_oid,
                "review_epoch": identity.review_epoch,
                "manifest_sha256": proposal.manifest_sha256,
                "captured_at": proposal.captured_at,
                "topics": topics,
                "requires_explicit_promotion": True,
            }

    def promote(
        self,
        workflow_store: ReviewFenceStore,
        request: KnowledgePromotionRequest,
    ) -> dict[str, object]:
        """CAS-promote exactly one explicitly reviewed proposal topic."""

        if request.reviewed_generic_attestation is not True:
            raise KnowledgeProposalError(
                "generic knowledge review attestation is required"
            )
        expected_manifest = request.manifest_sha256
        expected_candidate = request.candidate_sha256
        approved = _approved_relative(request.approved_path)
        payload = request.reviewed_content.encode("utf-8")
        recovered = self._recover_exact_promotion(request, payload)
        if recovered is not None:
            return recovered
        self._assert_live(workflow_store, request.identity)
        with self._lock():
            proposal = self._load_locked(
                request.identity,
                expected_manifest_sha256=expected_manifest,
            )
            topic = next(
                (
                    item
                    for item in proposal.topics
                    if item.path == request.candidate_path
                ),
                None,
            )
            if topic is None or topic.sha256 != expected_candidate:
                raise KnowledgeProposalConflict(
                    "knowledge proposal topic changed during review"
                )
            marker = self._promotion_marker(proposal, topic)
            pending = marker.with_name(f".{marker.name}.pending")
            reviewed_sha256 = hashlib.sha256(payload).hexdigest()
            binding = _promotion_binding(request, payload)
            _ensure_durable_directory(marker.parent, root=self.root)
            if _path_exists(marker):
                _redurable_plain_file(marker, root=self.root)
                return _matching_promotion_receipt(marker, binding)
            recovering = _path_exists(pending)
            if recovering:
                _redurable_plain_file(pending, root=self.root)
                receipt = _matching_promotion_receipt(pending, binding)
            else:
                receipt = {
                    **binding,
                    "promoted_at": datetime.now(UTC).isoformat(),
                }
                _write_new_file(pending, _json_bytes(receipt))
                _sync_directory(pending.parent)

            expected_approved = request.expected_approved_sha256
            with self._approved_lock():
                observed = self._approved_state_locked(approved.as_posix())
                if observed == expected_approved:
                    target = self.approved_root.joinpath(*approved.parts)
                    _ensure_durable_directory(
                        target.parent,
                        root=self.approved_root,
                    )
                    _atomic_replace(target, payload)
                elif recovering and observed == reviewed_sha256:
                    _redurable_plain_file(
                        self.approved_root.joinpath(*approved.parts),
                        root=self.approved_root,
                    )
                else:
                    if not recovering:
                        _unlink_durable(pending)
                    raise KnowledgeProposalConflict(
                        "approved knowledge changed during review"
                    )
            _finalize_promotion(pending, marker)
            return receipt

    def _recover_exact_promotion(
        self,
        request: KnowledgePromotionRequest,
        payload: bytes,
    ) -> dict[str, object] | None:
        binding = _promotion_binding(request, payload)
        marker = self._promotion_marker_for(
            request.identity,
            request.candidate_path,
        )
        pending = marker.with_name(f".{marker.name}.pending")
        with self._lock():
            if _path_exists(marker):
                _redurable_plain_file(marker, root=self.root)
                return _matching_promotion_receipt(marker, binding)
            if not _path_exists(pending):
                return None
            _redurable_plain_file(pending, root=self.root)
            receipt = _matching_promotion_receipt(pending, binding)
            with self._approved_lock():
                observed = self._approved_state_locked(request.approved_path)
                if observed == binding["approved_sha256"]:
                    approved = _approved_relative(request.approved_path)
                    _redurable_plain_file(
                        self.approved_root.joinpath(*approved.parts),
                        root=self.approved_root,
                    )
                    _finalize_promotion(pending, marker)
                    return receipt
                if observed != request.expected_approved_sha256:
                    raise KnowledgeProposalConflict(
                        "approved knowledge changed during promotion recovery"
                    )
            return None

    def discard_job(
        self,
        job_id: int,
        *,
        keep_review_epoch: int | None = None,
    ) -> int:
        """Delete this job's drafts and sealed proposals, never approved files."""

        validated = validate_signed_int32(
            job_id,
            label="knowledge proposal job id",
        )
        if keep_review_epoch is not None and (
            isinstance(keep_review_epoch, bool)
            or not isinstance(keep_review_epoch, int)
            or not 1 <= keep_review_epoch <= SIGNED_INT64_MAX
        ):
            raise KnowledgeProposalError("knowledge proposal review epoch is invalid")
        with self._lock():
            self._reconcile_promotions_locked(validated)
            return self._discard_job_locked(
                validated,
                keep_review_epoch=keep_review_epoch,
            )

    def _load_locked(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        expected_manifest_sha256: str | None = None,
    ) -> KnowledgeProposal:
        proposal = self._load_proposal_root(
            self._sealed_round(identity.round),
            expected_manifest_sha256=expected_manifest_sha256,
        )
        if proposal.identity != identity:
            raise KnowledgeProposalConflict("knowledge proposal identity is stale")
        return proposal

    def _load_proposal_root(
        self,
        root: Path,
        *,
        expected_manifest_sha256: str | None = None,
    ) -> KnowledgeProposal:
        _require_plain_directory(root)
        manifest_path = root / _MANIFEST
        payload = _read_plain_file(manifest_path, max_bytes=64 * 1024)
        observed_manifest = hashlib.sha256(payload).hexdigest()
        if (
            expected_manifest_sha256 is not None
            and observed_manifest
            != _digest(
                expected_manifest_sha256,
                label="knowledge proposal manifest",
            )
        ):
            raise KnowledgeProposalConflict(
                "knowledge proposal changed during review"
            )
        manifest = _parse_json(payload, label="knowledge proposal manifest")
        expected_keys = {
            "profile",
            "captured_at",
            "job_id",
            "apex_domain_id",
            "candidate_commit_oid",
            "review_epoch",
            "adopted_from_epoch",
            "topics",
        }
        if set(manifest) != expected_keys or manifest.get("profile") != PROPOSAL_PROFILE:
            raise KnowledgeProposalError("knowledge proposal manifest is malformed")
        manifest_identity = KnowledgeProposalIdentity(
            job_id=manifest.get("job_id"),  # type: ignore[arg-type]
            apex_domain_id=manifest.get("apex_domain_id"),  # type: ignore[arg-type]
            candidate_commit_oid=manifest.get("candidate_commit_oid"),  # type: ignore[arg-type]
            review_epoch=manifest.get("review_epoch"),  # type: ignore[arg-type]
        )
        captured_at = manifest.get("captured_at")
        if type(captured_at) is not str or not captured_at.strip():
            raise KnowledgeProposalError("knowledge proposal manifest is malformed")
        adopted_from_epoch = _adopted_from_epoch(
            manifest.get("adopted_from_epoch"),
            review_epoch=manifest_identity.review_epoch,
        )
        topics = _topics_from_manifest(manifest.get("topics"), root / _FILES)
        observed_topics = _capture_topics(root / _FILES)
        if [
            (item.path, item.sha256, item.payload) for item in topics
        ] != [
            (item.path, item.sha256, item.payload) for item in observed_topics
        ]:
            raise KnowledgeProposalConflict(
                "knowledge proposal files changed during review"
            )
        return KnowledgeProposal(
            identity=manifest_identity,
            manifest_path=manifest_path,
            manifest_sha256=observed_manifest,
            captured_at=captured_at,
            adopted_from_epoch=adopted_from_epoch,
            topics=topics,
        )

    def _load_draft_binding(self, draft: Path) -> _DraftBinding:
        _require_plain_directory(draft)
        value = _parse_json(
            _read_plain_file(draft / _MANIFEST, max_bytes=4096),
            label="knowledge proposal draft identity",
        )
        if set(value) != {
            "profile",
            "job_id",
            "apex_domain_id",
            "review_epoch",
            "candidate_commit_oid",
            "adopted_from_epoch",
        } or value.get("profile") != _DRAFT_PROFILE:
            raise KnowledgeProposalError(
                "knowledge proposal draft identity is malformed"
            )
        proposal_round = KnowledgeProposalRound(
            job_id=value.get("job_id"),  # type: ignore[arg-type]
            apex_domain_id=value.get("apex_domain_id"),  # type: ignore[arg-type]
            review_epoch=value.get("review_epoch"),  # type: ignore[arg-type]
        )
        raw_commit = value.get("candidate_commit_oid")
        commit = None if raw_commit is None else _commit_oid(raw_commit)
        return _DraftBinding(
            proposal_round=proposal_round,
            candidate_commit_oid=commit,
            adopted_from_epoch=_adopted_from_epoch(
                value.get("adopted_from_epoch"),
                review_epoch=proposal_round.review_epoch,
            ),
        )

    def _binding_path(self, job_id: int) -> Path:
        return self.root / "bindings" / f"job-{job_id}.json"

    def _load_binding_pointer(self, job_id: int) -> _BindingPointer | None:
        path = self._binding_path(job_id)
        if not _path_exists(path):
            return None
        value = _parse_json(
            _read_plain_file(path, max_bytes=4096),
            label="knowledge proposal binding",
        )
        if set(value) != {
            "profile",
            "job_id",
            "apex_domain_id",
            "candidate_commit_oid",
            "review_epoch",
            "predecessor_epoch",
        } or value.get("profile") != _BINDING_PROFILE:
            raise KnowledgeProposalError("knowledge proposal binding is malformed")
        identity = KnowledgeProposalIdentity(
            job_id=value.get("job_id"),  # type: ignore[arg-type]
            apex_domain_id=value.get("apex_domain_id"),  # type: ignore[arg-type]
            candidate_commit_oid=value.get("candidate_commit_oid"),  # type: ignore[arg-type]
            review_epoch=value.get("review_epoch"),  # type: ignore[arg-type]
        )
        return _BindingPointer(
            identity=identity,
            predecessor_epoch=_adopted_from_epoch(
                value.get("predecessor_epoch"),
                review_epoch=identity.review_epoch,
            ),
        )

    def _write_binding_pointer_locked(self, pointer: _BindingPointer) -> None:
        path = self._binding_path(pointer.identity.job_id)
        _ensure_durable_directory(path.parent, root=self.root)
        _atomic_replace(
            path,
            _json_bytes(
                {
                    "profile": _BINDING_PROFILE,
                    "job_id": pointer.identity.job_id,
                    "apex_domain_id": pointer.identity.apex_domain_id,
                    "candidate_commit_oid": pointer.identity.candidate_commit_oid,
                    "review_epoch": pointer.identity.review_epoch,
                    "predecessor_epoch": pointer.predecessor_epoch,
                }
            ),
        )

    def _next_binding_pointer_locked(
        self,
        identity: KnowledgeProposalIdentity,
        *,
        expected_commit_oid: str | None,
    ) -> tuple[_BindingPointer | None, _BindingPointer]:
        current = self._load_binding_pointer(identity.job_id)
        if current is not None and current.identity == identity:
            return current, current
        if current is None:
            predecessor = None
        elif (
            current.identity.job_id == identity.job_id
            and current.identity.apex_domain_id == identity.apex_domain_id
            and current.identity.review_epoch == identity.review_epoch
            and current.identity.candidate_commit_oid == expected_commit_oid
        ):
            predecessor = current.predecessor_epoch
        else:
            raise KnowledgeProposalConflict(
                "knowledge proposal binding changed"
            )
        return current, _BindingPointer(
            identity=identity,
            predecessor_epoch=predecessor,
        )

    def _recover_binding_pointer_locked(
        self,
        pointer: _BindingPointer,
    ) -> _BindingPointer:
        """Close the two atomic manifest/pointer gaps without scanning epochs."""

        states = self._round_states(pointer.identity.round)
        if len(states) > 1:
            raise KnowledgeProposalConflict(
                "knowledge proposal round has conflicting states"
            )
        if not states:
            if pointer.predecessor_epoch is None:
                raise KnowledgeProposalConflict(
                    "bound knowledge proposal is unavailable"
                )
            source = KnowledgeProposalIdentity(
                job_id=pointer.identity.job_id,
                apex_domain_id=pointer.identity.apex_domain_id,
                candidate_commit_oid=pointer.identity.candidate_commit_oid,
                review_epoch=pointer.predecessor_epoch,
            )
            self._adopt_locked(source, pointer.identity)
            return pointer

        state, path = states[0]
        if state == "draft":
            binding = self._load_draft_binding(path)
            if self._draft_matches(binding, pointer.identity):
                self._require_pointer_target(pointer, state, path)
                return pointer
            if (
                binding.proposal_round == pointer.identity.round
                and binding.candidate_commit_oid is None
                and pointer.predecessor_epoch is None
            ):
                _atomic_replace(
                    path / _MANIFEST,
                    _draft_payload(
                        _DraftBinding(
                            proposal_round=pointer.identity.round,
                            candidate_commit_oid=(
                                pointer.identity.candidate_commit_oid
                            ),
                            adopted_from_epoch=None,
                        )
                    ),
                )
                return pointer
            if (
                binding.proposal_round == pointer.identity.round
                and binding.candidate_commit_oid is not None
                and binding.adopted_from_epoch == pointer.predecessor_epoch
            ):
                recovered = _BindingPointer(
                    identity=binding.proposal_round.bind(
                        binding.candidate_commit_oid
                    ),
                    predecessor_epoch=pointer.predecessor_epoch,
                )
                self._write_binding_pointer_locked(recovered)
                return recovered
            staged_identity = (
                None
                if binding.candidate_commit_oid is None
                else binding.proposal_round.bind(binding.candidate_commit_oid)
            )
            adopted_from = binding.adopted_from_epoch
        else:
            if _manifest_profile(path) == _DRAFT_PROFILE:
                binding = self._load_draft_binding(path)
                if (
                    not self._draft_matches(binding, pointer.identity)
                    or binding.adopted_from_epoch
                    != pointer.predecessor_epoch
                ):
                    raise KnowledgeProposalConflict(
                        "reopened knowledge proposal lineage is stale"
                    )
                draft = self._draft_round(pointer.identity.round)
                _ensure_durable_directory(draft.parent, root=self.root)
                _move_reopened_round(path, draft)
                _prune_empty(path.parent, stop=self.root / "sealed")
                return pointer
            proposal = self._load_proposal_root(path)
            if proposal.identity == pointer.identity:
                self._require_pointer_target(pointer, state, path)
                return pointer
            staged_identity = proposal.identity
            adopted_from = proposal.adopted_from_epoch

        if (
            staged_identity is None
            or staged_identity.job_id != pointer.identity.job_id
            or staged_identity.apex_domain_id
            != pointer.identity.apex_domain_id
            or staged_identity.candidate_commit_oid
            != pointer.identity.candidate_commit_oid
            or staged_identity.review_epoch <= pointer.identity.review_epoch
            or adopted_from != pointer.identity.review_epoch
        ):
            raise KnowledgeProposalConflict(
                "knowledge proposal binding transition is stale"
            )
        self._adopt_locked(pointer.identity, staged_identity)
        recovered = self._load_binding_pointer(pointer.identity.job_id)
        if recovered is None or recovered.identity != staged_identity:
            raise KnowledgeProposalConflict(
                "knowledge proposal binding recovery failed"
            )
        return recovered

    def _adopt_locked(
        self,
        source: KnowledgeProposalIdentity,
        target: KnowledgeProposalIdentity,
    ) -> KnowledgeProposalAdoption:
        _require_adoption_pair(source, target)
        source_states = self._round_states(source.round)
        target_states = self._round_states(target.round)
        if len(source_states) > 1 or len(target_states) > 1:
            raise KnowledgeProposalConflict(
                "knowledge proposal round has conflicting states"
            )
        if target_states:
            if source_states:
                raise KnowledgeProposalConflict(
                    "source and target knowledge proposals both exist"
                )
            state, path = target_states[0]
            self._require_adopted_target(
                state,
                path,
                source=source,
                target=target,
            )
            self._write_binding_pointer_locked(
                _BindingPointer(
                    identity=target,
                    predecessor_epoch=source.review_epoch,
                )
            )
            return KnowledgeProposalAdoption(state=state, workspace=path / _FILES)
        if not source_states:
            raise KnowledgeProposalConflict(
                "source knowledge proposal is unavailable"
            )

        state, source_path = source_states[0]
        target_path = (
            self._draft_round(target.round)
            if state == "draft"
            else self._sealed_round(target.round)
        )
        if state == "draft":
            binding = self._load_draft_binding(source_path)
            transition = _DraftBinding(
                proposal_round=target.round,
                candidate_commit_oid=target.candidate_commit_oid,
                adopted_from_epoch=source.review_epoch,
            )
            if binding == transition:
                pass
            elif (
                binding.proposal_round == source.round
                and binding.candidate_commit_oid == source.candidate_commit_oid
            ):
                _atomic_replace(
                    source_path / _MANIFEST,
                    _draft_payload(transition),
                )
            elif (
                binding.proposal_round.job_id == source.job_id
                and binding.proposal_round.apex_domain_id
                == source.apex_domain_id
                and binding.candidate_commit_oid
                == source.candidate_commit_oid
                and source.review_epoch
                < binding.proposal_round.review_epoch
                < target.review_epoch
                and binding.adopted_from_epoch == source.review_epoch
            ):
                _atomic_replace(
                    source_path / _MANIFEST,
                    _draft_payload(transition),
                )
            else:
                raise KnowledgeProposalConflict(
                    "source knowledge proposal identity is stale"
                )
        else:
            proposal = self._load_proposal_root(source_path)
            if (
                proposal.identity == target
                and proposal.adopted_from_epoch == source.review_epoch
            ):
                pass
            elif proposal.identity == source:
                _atomic_replace(
                    source_path / _MANIFEST,
                    _proposal_payload(
                        target,
                        captured_at=proposal.captured_at,
                        adopted_from_epoch=source.review_epoch,
                        topics=proposal.topics,
                    ),
                )
            elif (
                proposal.identity.job_id == source.job_id
                and proposal.identity.apex_domain_id == source.apex_domain_id
                and proposal.identity.candidate_commit_oid
                == source.candidate_commit_oid
                and source.review_epoch
                < proposal.identity.review_epoch
                < target.review_epoch
                and proposal.adopted_from_epoch == source.review_epoch
            ):
                _atomic_replace(
                    source_path / _MANIFEST,
                    _proposal_payload(
                        target,
                        captured_at=proposal.captured_at,
                        adopted_from_epoch=source.review_epoch,
                        topics=proposal.topics,
                    ),
                )
            else:
                raise KnowledgeProposalConflict(
                    "source knowledge proposal identity is stale"
                )

        self._write_binding_pointer_locked(
            _BindingPointer(
                identity=target,
                predecessor_epoch=source.review_epoch,
            )
        )
        _ensure_durable_directory(target_path.parent, root=self.root)
        _move_adopted_round(source_path, target_path)
        self._require_adopted_target(
            state,
            target_path,
            source=source,
            target=target,
        )
        return KnowledgeProposalAdoption(
            state=state,
            workspace=target_path / _FILES,
        )

    def _round_states(
        self,
        proposal_round: KnowledgeProposalRound,
    ) -> list[tuple[Literal["draft", "sealed"], Path]]:
        return [
            (state, path)
            for state, path in (
                ("draft", self._draft_round(proposal_round)),
                ("sealed", self._sealed_round(proposal_round)),
            )
            if _path_exists(path)
        ]

    def _require_adopted_target(
        self,
        state: Literal["draft", "sealed"],
        path: Path,
        *,
        source: KnowledgeProposalIdentity,
        target: KnowledgeProposalIdentity,
    ) -> None:
        adopted_from: int | None
        if state == "draft":
            binding = self._load_draft_binding(path)
            valid = self._draft_matches(binding, target)
            adopted_from = binding.adopted_from_epoch
        else:
            proposal = self._load_proposal_root(path)
            valid = proposal.identity == target
            adopted_from = proposal.adopted_from_epoch
        if not valid or adopted_from != source.review_epoch:
            raise KnowledgeProposalConflict(
                "adopted knowledge proposal identity is stale"
            )

    def _require_pointer_target(
        self,
        pointer: _BindingPointer,
        state: Literal["draft", "sealed"],
        path: Path,
    ) -> None:
        if state == "draft":
            binding = self._load_draft_binding(path)
            valid = (
                self._draft_matches(binding, pointer.identity)
                and binding.adopted_from_epoch == pointer.predecessor_epoch
            )
        else:
            proposal = self._load_proposal_root(path)
            valid = (
                proposal.identity == pointer.identity
                and proposal.adopted_from_epoch == pointer.predecessor_epoch
            )
        if not valid:
            raise KnowledgeProposalConflict(
                "bound knowledge proposal lineage is stale"
            )

    @staticmethod
    def _draft_matches(
        binding: _DraftBinding,
        identity: KnowledgeProposalIdentity,
    ) -> bool:
        return (
            binding.proposal_round == identity.round
            and binding.candidate_commit_oid == identity.candidate_commit_oid
        )

    def _draft_round(self, proposal_round: KnowledgeProposalRound) -> Path:
        return (
            self.root
            / "drafts"
            / f"job-{proposal_round.job_id}"
            / f"epoch-{proposal_round.review_epoch}"
        )

    def _sealed_round(self, proposal_round: KnowledgeProposalRound) -> Path:
        return (
            self.root
            / "sealed"
            / f"job-{proposal_round.job_id}"
            / f"epoch-{proposal_round.review_epoch}"
        )

    def _promotion_marker(
        self,
        proposal: KnowledgeProposal,
        topic: KnowledgeProposalTopic,
    ) -> Path:
        return self._promotion_marker_for(proposal.identity, topic.path)

    def _promotion_marker_for(
        self,
        identity: KnowledgeProposalIdentity,
        candidate_path: str,
    ) -> Path:
        name = hashlib.sha256(candidate_path.encode("utf-8")).hexdigest() + ".json"
        return (
            self.root
            / _MARKERS
            / f"job-{identity.job_id}"
            / f"epoch-{identity.review_epoch}"
            / name
        )

    def _approved_state_locked(self, approved_path: str) -> str | None:
        approved = _approved_relative(approved_path)
        target = self.approved_root.joinpath(*approved.parts)
        _reject_symlink_ancestors(target.parent)
        try:
            payload = _read_plain_file(target, max_bytes=MAX_APPROVED_TOPIC_BYTES)
        except FileNotFoundError:
            return None
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise KnowledgeProposalError(
                "approved knowledge must be UTF-8"
            ) from exc
        return hashlib.sha256(payload).hexdigest()

    def _reconcile_promotions_locked(self, job_id: int) -> int:
        job_root = self.root / _MARKERS / f"job-{job_id}"
        if not _path_exists(job_root):
            return 0
        _require_plain_directory(job_root)
        pending_files: list[Path] = []
        for epoch_root in sorted(job_root.iterdir()):
            _require_plain_directory(epoch_root)
            for path in sorted(epoch_root.iterdir()):
                if path.name.startswith(".") and path.name.endswith(
                    ".json.pending"
                ):
                    pending_files.append(path)
        settled = 0
        with self._approved_lock():
            for pending in pending_files:
                _redurable_plain_file(pending, root=self.root)
                receipt = _validated_promotion_receipt(pending)
                receipt_identity = KnowledgeProposalIdentity(
                    job_id=receipt["job_id"],  # type: ignore[arg-type]
                    apex_domain_id=receipt["apex_domain_id"],  # type: ignore[arg-type]
                    candidate_commit_oid=receipt["candidate_commit_oid"],  # type: ignore[arg-type]
                    review_epoch=receipt["review_epoch"],  # type: ignore[arg-type]
                )
                expected_marker = self._promotion_marker_for(
                    receipt_identity,
                    str(receipt["candidate_path"]),
                )
                expected_pending = expected_marker.with_name(
                    f".{expected_marker.name}.pending"
                )
                if (
                    receipt["job_id"] != job_id
                    or pending.parent.name != f"epoch-{receipt['review_epoch']}"
                    or pending != expected_pending
                ):
                    raise KnowledgeProposalConflict(
                        "knowledge promotion journal identity is stale"
                    )
                marker = pending.with_name(
                    pending.name[1 : -len(".pending")]
                )
                binding = {
                    key: value
                    for key, value in receipt.items()
                    if key != "promoted_at"
                }
                if _path_exists(marker):
                    _redurable_plain_file(marker, root=self.root)
                    if _matching_promotion_receipt(marker, binding) != receipt:
                        raise KnowledgeProposalConflict(
                            "knowledge promotion receipts disagree"
                        )
                    _unlink_durable(pending)
                    settled += 1
                    continue
                observed = self._approved_state_locked(
                    str(receipt["approved_path"])
                )
                if observed == receipt["approved_sha256"]:
                    approved = _approved_relative(receipt["approved_path"])
                    _redurable_plain_file(
                        self.approved_root.joinpath(*approved.parts),
                        root=self.approved_root,
                    )
                    _finalize_promotion(pending, marker)
                elif observed == receipt["previous_approved_sha256"]:
                    _unlink_durable(pending)
                else:
                    raise KnowledgeProposalConflict(
                        "pending promotion cannot be reconciled"
                    )
                settled += 1
        return settled

    def _discard_job_locked(
        self,
        job_id: int,
        *,
        keep_review_epoch: int | None,
    ) -> int:
        binding_path = self._binding_path(job_id)
        pointer = self._load_binding_pointer(job_id)
        if (
            pointer is not None
            and keep_review_epoch is not None
            and pointer.identity.review_epoch == keep_review_epoch
        ):
            self._recover_binding_pointer_locked(pointer)
        elif _path_exists(binding_path):
            _unlink_durable(binding_path)
            _prune_empty(binding_path.parent, stop=self.root)

        removed = 0
        for state in ("drafts", "sealed"):
            job = self.root / state / f"job-{job_id}"
            if not _path_exists(job):
                continue
            _require_plain_directory(job)
            for child in tuple(job.iterdir()):
                _require_plain_directory(child)
                if child.name == f"epoch-{keep_review_epoch}":
                    continue
                _remove_tree_durable(child)
                removed += 1
            if not any(job.iterdir()):
                job.rmdir()
                _sync_directory(job.parent)
        return removed

    @staticmethod
    def _assert_live(
        workflow_store: ReviewFenceStore,
        identity: KnowledgeProposalIdentity,
    ) -> None:
        snapshot = workflow_store.assert_review_fence(
            identity.job_id,
            expected_commit_oid=identity.candidate_commit_oid,
            expected_review_epoch=identity.review_epoch,
        )
        observed = (
            getattr(snapshot, "job_id", None),
            getattr(snapshot, "apex_domain_id", None),
            getattr(snapshot, "candidate_commit_oid", None),
            getattr(snapshot, "claim_epoch", None),
        )
        expected = (
            identity.job_id,
            identity.apex_domain_id,
            identity.candidate_commit_oid,
            identity.review_epoch,
        )
        if observed != expected:
            raise KnowledgeProposalConflict("knowledge proposal review identity is stale")

    @contextmanager
    def _lock(self) -> Iterator[None]:
        _ensure_plain_directory(self.root)
        with _directory_lock(self.root):
            yield

    @contextmanager
    def _approved_lock(self) -> Iterator[None]:
        _ensure_plain_directory(self.approved_root)
        with _directory_lock(self.approved_root):
            yield


def _draft_payload(binding: _DraftBinding) -> bytes:
    return _json_bytes(
        {
            "profile": _DRAFT_PROFILE,
            "job_id": binding.proposal_round.job_id,
            "apex_domain_id": binding.proposal_round.apex_domain_id,
            "review_epoch": binding.proposal_round.review_epoch,
            "candidate_commit_oid": binding.candidate_commit_oid,
            "adopted_from_epoch": binding.adopted_from_epoch,
        }
    )


def _require_adoption_pair(
    source: KnowledgeProposalIdentity,
    target: KnowledgeProposalIdentity,
) -> None:
    if (
        type(source) is not KnowledgeProposalIdentity
        or type(target) is not KnowledgeProposalIdentity
        or source.job_id != target.job_id
        or source.apex_domain_id != target.apex_domain_id
        or source.candidate_commit_oid != target.candidate_commit_oid
        or target.review_epoch <= source.review_epoch
    ):
        raise KnowledgeProposalError(
            "knowledge proposal adoption identities are incompatible"
        )


def _move_adopted_round(source: Path, target: Path) -> None:
    os.replace(source, target)
    _sync_directory(target.parent)


def _move_reopened_round(source: Path, target: Path) -> None:
    os.replace(source, target)
    _sync_directory(source.parent)
    if target.parent != source.parent:
        _sync_directory(target.parent)


def _proposal_payload(
    identity: KnowledgeProposalIdentity,
    *,
    captured_at: str,
    adopted_from_epoch: int | None,
    topics: tuple[KnowledgeProposalTopic, ...],
) -> bytes:
    _adopted_from_epoch(
        adopted_from_epoch,
        review_epoch=identity.review_epoch,
    )
    return _json_bytes(
        {
            "profile": PROPOSAL_PROFILE,
            "captured_at": captured_at,
            "job_id": identity.job_id,
            "apex_domain_id": identity.apex_domain_id,
            "candidate_commit_oid": identity.candidate_commit_oid,
            "review_epoch": identity.review_epoch,
            "adopted_from_epoch": adopted_from_epoch,
            "topics": [
                {
                    "path": topic.path,
                    "bytes": topic.byte_count,
                    "sha256": topic.sha256,
                }
                for topic in topics
            ],
        }
    )


def _matching_promotion_receipt(
    path: Path,
    binding: Mapping[str, object],
) -> dict[str, object]:
    receipt = _validated_promotion_receipt(path)
    if (
        any(receipt.get(key) != value for key, value in binding.items())
    ):
        raise KnowledgeProposalConflict(
            "a different knowledge promotion already exists"
        )
    return receipt


def _validated_promotion_receipt(path: Path) -> dict[str, object]:
    receipt = _parse_json(
        _read_plain_file(path, max_bytes=32 * 1024),
        label="knowledge promotion receipt",
    )
    if (
        set(receipt) != _PROMOTION_RECEIPT_KEYS
        or receipt.get("profile") != PROMOTION_PROFILE
        or receipt.get("reviewed_generic_attestation") is not True
    ):
        raise KnowledgeProposalError("knowledge promotion receipt is malformed")
    KnowledgeProposalIdentity(
        job_id=receipt.get("job_id"),  # type: ignore[arg-type]
        apex_domain_id=receipt.get("apex_domain_id"),  # type: ignore[arg-type]
        candidate_commit_oid=receipt.get("candidate_commit_oid"),  # type: ignore[arg-type]
        review_epoch=receipt.get("review_epoch"),  # type: ignore[arg-type]
    )
    _digest(receipt.get("manifest_sha256"), label="proposal manifest")
    _topic_relative(receipt.get("candidate_path"))
    _digest(receipt.get("candidate_sha256"), label="proposal topic")
    _approved_relative(receipt.get("approved_path"))
    _optional_digest(
        receipt.get("previous_approved_sha256"),
        label="previous approved knowledge",
    )
    _digest(receipt.get("approved_sha256"), label="approved knowledge")
    byte_count = receipt.get("approved_bytes")
    if (
        isinstance(byte_count, bool)
        or not isinstance(byte_count, int)
        or not 1 <= byte_count <= MAX_PROPOSAL_TOPIC_BYTES
    ):
        raise KnowledgeProposalError("knowledge promotion receipt is malformed")
    _nonempty_text(receipt.get("promoted_at"), label="promotion time")
    return receipt


def _promotion_binding(
    request: KnowledgePromotionRequest,
    payload: bytes,
) -> dict[str, object]:
    return {
        "profile": PROMOTION_PROFILE,
        "job_id": request.identity.job_id,
        "apex_domain_id": request.identity.apex_domain_id,
        "candidate_commit_oid": request.identity.candidate_commit_oid,
        "review_epoch": request.identity.review_epoch,
        "manifest_sha256": request.manifest_sha256,
        "candidate_path": request.candidate_path,
        "candidate_sha256": request.candidate_sha256,
        "approved_path": request.approved_path,
        "previous_approved_sha256": request.expected_approved_sha256,
        "approved_sha256": hashlib.sha256(payload).hexdigest(),
        "approved_bytes": len(payload),
        "reviewed_generic_attestation": True,
    }


def _finalize_promotion(pending: Path, marker: Path) -> None:
    os.replace(pending, marker)
    _sync_directory(marker.parent)


def _unlink_durable(path: Path) -> None:
    path.unlink(missing_ok=True)
    _sync_directory(path.parent)


def _capture_topics(
    root: Path,
) -> tuple[KnowledgeProposalTopic, ...]:
    _require_plain_directory(root)
    topics: list[KnowledgeProposalTopic] = []
    entries = 0
    for directory, directory_names, file_names in os.walk(root, followlinks=False):
        current = Path(directory)
        for name in tuple(directory_names):
            entries += 1
            child = current / name
            _require_plain_directory(child)
        for name in file_names:
            entries += 1
            path = current / name
            relative = _topic_relative(path.relative_to(root).as_posix())
            payload = _read_plain_file(path, max_bytes=MAX_PROPOSAL_TOPIC_BYTES)
            if not payload:
                raise KnowledgeProposalError("knowledge proposal topics must not be empty")
            try:
                payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise KnowledgeProposalError(
                    "knowledge proposal topics must be UTF-8"
                ) from exc
            topics.append(
                KnowledgeProposalTopic(
                    path=relative.as_posix(),
                    payload=payload,
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            )
        if entries > MAX_PROPOSAL_TREE_ENTRIES:
            raise KnowledgeProposalError("knowledge proposal tree is too large")
    topics.sort(key=lambda topic: topic.path)
    if len(topics) > MAX_PROPOSAL_TOPICS:
        raise KnowledgeProposalError("knowledge proposal has too many topics")
    if sum(topic.byte_count for topic in topics) > MAX_PROPOSAL_BYTES:
        raise KnowledgeProposalError("knowledge proposal byte budget exceeded")
    return tuple(topics)


def _topics_from_manifest(value: object, root: Path) -> tuple[KnowledgeProposalTopic, ...]:
    if not isinstance(value, list) or len(value) > MAX_PROPOSAL_TOPICS:
        raise KnowledgeProposalError("knowledge proposal manifest is malformed")
    topics: list[KnowledgeProposalTopic] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"path", "bytes", "sha256"}:
            raise KnowledgeProposalError("knowledge proposal manifest is malformed")
        relative = _topic_relative(item.get("path"))
        size = item.get("bytes")
        if (
            isinstance(size, bool)
            or not isinstance(size, int)
            or not 1 <= size <= MAX_PROPOSAL_TOPIC_BYTES
        ):
            raise KnowledgeProposalError("knowledge proposal manifest is malformed")
        digest = _digest(item.get("sha256"), label="knowledge proposal topic")
        payload = _read_plain_file(
            root.joinpath(*relative.parts),
            max_bytes=MAX_PROPOSAL_TOPIC_BYTES,
        )
        if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
            raise KnowledgeProposalConflict(
                "knowledge proposal files changed during review"
            )
        topics.append(
            KnowledgeProposalTopic(relative.as_posix(), payload, digest)
        )
    if [topic.path for topic in topics] != sorted({topic.path for topic in topics}):
        raise KnowledgeProposalError("knowledge proposal manifest is not canonical")
    if sum(topic.byte_count for topic in topics) > MAX_PROPOSAL_BYTES:
        raise KnowledgeProposalError("knowledge proposal manifest exceeds its budget")
    return tuple(topics)


def _topic_relative(value: object) -> Path:
    relative = _safe_markdown_relative(value, label="knowledge proposal topic")
    parts = relative.parts
    if not (
        (len(parts) >= 2 and parts[0] == "principles")
        or (len(parts) >= 3 and parts[0] == "site-types")
    ):
        raise KnowledgeProposalError(
            "knowledge proposal topics must use principles/<topic>.md or "
            "site-types/<type>/<topic>.md"
        )
    return relative


def _approved_relative(value: object) -> Path:
    return _safe_markdown_relative(value, label="approved knowledge topic")


def _safe_markdown_relative(value: object, *, label: str) -> Path:
    if type(value) is not str or not value or value != value.strip():
        raise KnowledgeProposalError(f"{label} path is invalid")
    if value.startswith("/") or "\\" in value:
        raise KnowledgeProposalError(f"{label} path is invalid")
    path = Path(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or path.suffix.lower() != ".md"
        or any(
            part in {"", ".", ".."}
            or part.startswith(".")
            or any(ord(character) < 32 for character in part)
            for part in path.parts
        )
    ):
        raise KnowledgeProposalError(f"{label} path is invalid")
    return path


def _commit_oid(value: object) -> str:
    try:
        encoded = value.encode("utf-8") if type(value) is str else b""
    except UnicodeEncodeError as exc:
        raise KnowledgeProposalError("candidate commit OID is invalid") from exc
    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or "\x00" in value
        or len(encoded) > 128
    ):
        raise KnowledgeProposalError("candidate commit OID is invalid")
    return value


def _digest(value: object, *, label: str) -> str:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise KnowledgeProposalError(f"{label} SHA-256 is invalid")
    return value


def _nonempty_text(value: object, *, label: str) -> str:
    try:
        encoded = value.encode("utf-8") if type(value) is str else b""
    except UnicodeEncodeError as exc:
        raise KnowledgeProposalError(f"{label} must be UTF-8 text") from exc
    if (
        type(value) is not str
        or not value.strip()
        or value != value.strip()
        or "\x00" in value
        or len(encoded) > 256
    ):
        raise KnowledgeProposalError(f"{label} must be normalized non-empty text")
    return value


def _optional_digest(value: object, *, label: str) -> str | None:
    return None if value is None else _digest(value, label=label)


def _optional_commit_oid(value: object) -> str | None:
    return None if value is None else _commit_oid(value)


def _adopted_from_epoch(value: object, *, review_epoch: int) -> int | None:
    if value is None:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value < review_epoch
    ):
        raise KnowledgeProposalError(
            "knowledge proposal adoption epoch is invalid"
        )
    return value


def _absolute(path: Path) -> Path:
    absolute = Path(path).expanduser().absolute()
    _reject_symlink_ancestors(absolute)
    return absolute


def _overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _path_exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _reject_symlink_ancestors(path: Path) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            metadata = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(metadata.st_mode):
            raise KnowledgeProposalError("knowledge path must not contain symlinks")


def _ensure_plain_directory(path: Path) -> None:
    _reject_symlink_ancestors(path)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except FileExistsError as exc:
        raise KnowledgeProposalError("knowledge root must be a plain directory") from exc
    _require_plain_directory(path)


def _ensure_durable_directory(path: Path, *, root: Path) -> None:
    """Create descendants one level at a time and persist every directory entry."""

    _require_plain_directory(root)
    if path != root and root not in path.parents:
        raise KnowledgeProposalError("knowledge directory escapes its durable root")
    missing: list[Path] = []
    current = path
    while current != root and not _path_exists(current):
        missing.append(current)
        current = current.parent
    _require_plain_directory(current)
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            _require_plain_directory(directory)
        else:
            _sync_directory(directory.parent)
    _require_plain_directory(path)
    _sync_directory_ancestry(path, root=root)


def _require_plain_directory(path: Path) -> None:
    try:
        metadata = path.lstat()
    except FileNotFoundError as exc:
        raise KnowledgeProposalError("knowledge directory is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise KnowledgeProposalError("knowledge directory must be a plain directory")


@contextmanager
def _directory_lock(root: Path) -> Iterator[None]:
    flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        flags |= os.O_DIRECTORY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(root, flags)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _read_plain_file(path: Path, *, max_bytes: int) -> bytes:
    try:
        initial = path.lstat()
    except FileNotFoundError:
        raise
    if (
        stat.S_ISLNK(initial.st_mode)
        or not stat.S_ISREG(initial.st_mode)
        or initial.st_size > max_bytes
    ):
        raise KnowledgeProposalError("knowledge file is not a bounded plain file")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise KnowledgeProposalError("knowledge file must be a plain file") from exc
    try:
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_size > max_bytes
            or (metadata.st_dev, metadata.st_ino)
            != (initial.st_dev, initial.st_ino)
        ):
            raise KnowledgeProposalError("knowledge file is not a bounded plain file")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            payload = handle.read(max_bytes + 1)
        final = os.fstat(descriptor)
        if (
            len(payload) != metadata.st_size
            or len(payload) > max_bytes
            or (final.st_size, final.st_mtime_ns, final.st_ctime_ns)
            != (metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)
        ):
            raise KnowledgeProposalError("knowledge file changed while it was read")
        return payload
    finally:
        os.close(descriptor)


def _redurable_plain_file(path: Path, *, root: Path) -> None:
    if path.parent != root and root not in path.parents:
        raise KnowledgeProposalError("knowledge file escapes its durable root")
    try:
        initial = path.lstat()
    except FileNotFoundError:
        raise
    if stat.S_ISLNK(initial.st_mode) or not stat.S_ISREG(initial.st_mode):
        raise KnowledgeProposalError("knowledge file must be a plain file")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or (metadata.st_dev, metadata.st_ino)
            != (initial.st_dev, initial.st_ino)
        ):
            raise KnowledgeProposalError("knowledge file changed before fsync")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    _sync_directory_ancestry(path.parent, root=root)


def _write_new_file(path: Path, payload: bytes) -> None:
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.close(descriptor)


def _atomic_replace(path: Path, payload: bytes) -> None:
    descriptor, raw = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(raw)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=True) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _parse_json(payload: bytes, *, label: str) -> dict[str, object]:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise KnowledgeProposalError(f"{label} is malformed") from exc
    if not isinstance(value, dict):
        raise KnowledgeProposalError(f"{label} is malformed")
    return value


def _manifest_profile(root: Path) -> object:
    return _parse_json(
        _read_plain_file(root / _MANIFEST, max_bytes=64 * 1024),
        label="knowledge proposal manifest",
    ).get("profile")


def _json_bytes(value: Mapping[str, object]) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_directory_ancestry(path: Path, *, root: Path) -> None:
    if path != root and root not in path.parents:
        raise KnowledgeProposalError("knowledge directory escapes its durable root")
    current = path
    while True:
        _require_plain_directory(current)
        _sync_directory(current)
        if current == root:
            return
        current = current.parent


def _sync_tree(root: Path) -> None:
    for directory, _names, _files in os.walk(root, topdown=False):
        _sync_directory(Path(directory))


def _remove_tree_durable(path: Path) -> None:
    parent = path.parent
    shutil.rmtree(path)
    _sync_directory(parent)


def _prune_empty(path: Path, *, stop: Path) -> None:
    current = path
    while current != stop and stop in current.parents:
        parent = current.parent
        try:
            current.rmdir()
        except OSError:
            return
        _sync_directory(parent)
        current = parent


def _plain_file_exists(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode)


__all__ = [
    "KnowledgePromotionRequest",
    "KnowledgeProposal",
    "KnowledgeProposalAdoption",
    "KnowledgeProposalConflict",
    "KnowledgeProposalStore",
    "KnowledgeProposalTopic",
    "MAX_PROPOSAL_BYTES",
    "MAX_PROPOSAL_TOPIC_BYTES",
    "MAX_PROPOSAL_TOPICS",
    "PROMOTION_PROFILE",
    "PROPOSAL_PROFILE",
]
