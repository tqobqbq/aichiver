"""Host-only controller for the disposable production qualification pass.

This module contains the target/cardinality oracle used by the one disposable
acceptance fixture.  It is physically excluded from model reference snapshots;
the model-visible lifecycle executor exposes only a site-neutral controller
protocol and never embeds these requirements.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import math
import os
import re
from threading import Thread, current_thread
import time

from webarchiver.site_ai.db_broker import BackendEndProof, TransactionState
from webarchiver.site_ai.db_broker_transaction import (
    BackendIdentity,
    BrokeredTransaction,
    BrokerPhase,
)
from webarchiver.site_ai.helper_rpc import (
    HelperCommandSliceEvidence,
    HelperEffectLedgerEvidence,
    InvocationHelperBroker,
)
from webarchiver.site_ai.invocation_supervisor import LinuxInvocation
from webarchiver.site_ai.platform_helpers import ProductionHelperBackend
from webarchiver.site_ai.transaction_helper_store import (
    PostgresTransactionHelperStore,
)
from webarchiver.site_ai.trial_evidence_manifest import (
    TrialEvidenceManifest,
)
from webarchiver.url_identity import canonical_wire_url


_EVIDENCE_ISSUER = object()
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_CHECKPOINTS = (
    "before_trial",
    "after_trial",
)
_TARGET_COUNT = 3
_PROBES_PER_TARGET = 2
_SLICE_NETWORK_ATTEMPTS = 1

PlanIdentity = tuple[int, str, int]
PlanScheduler = Callable[
    [str, tuple[PlanIdentity, ...]],
    Sequence[PlanIdentity],
]
EvidenceObserver = Callable[
    [BrokeredTransaction, LinuxInvocation, "QualificationPlanProbeEvidence"],
    None,
]


class ProductionQualificationUnavailable(RuntimeError):
    """The exact private production proof could not be established."""


@dataclass(frozen=True, slots=True)
class QualificationPlanProbeEvidence:
    """One exact settled-invocation proof, claimable only after rollback."""

    invocation: LinuxInvocation
    transaction: BrokeredTransaction
    candidate_digest: str
    apex_domain_id: int
    entry_urls: tuple[str, ...]
    attempts_by_url: tuple[int, ...]
    successes_by_url: tuple[int, ...]
    phases: tuple[str, ...]
    plan_identities: tuple[PlanIdentity, ...]
    trial_result: TrialEvidenceManifest
    helper_effect_ledger: HelperEffectLedgerEvidence
    db_backend_pid: int
    db_backend_start: object
    owner_pid: int
    owner_thread: Thread
    issuer: object

    def __post_init__(self) -> None:
        invocation = self.invocation
        transaction = self.transaction
        helper = getattr(invocation, "_helper", None)
        backend = getattr(helper, "backend", None)
        store = getattr(backend, "store", None)
        transaction_proof = transaction.settlement_proof
        backend_identity = transaction.backend_identity
        invocation_proof = invocation.settlement_proof
        if (
            self.issuer is not _EVIDENCE_ISSUER
            or type(invocation) is not LinuxInvocation
            or type(transaction) is not BrokeredTransaction
            or self.owner_pid != os.getpid()
            or self.owner_thread is not current_thread()
            or invocation._owner_pid != self.owner_pid
            or invocation._owner_thread is not self.owner_thread
            or invocation._transaction is not transaction
            or invocation._contract.digest != self.candidate_digest
            or invocation._apex_domain_id != self.apex_domain_id
            or transaction.phase is not BrokerPhase.SETTLED
            or transaction_proof is None
            or not transaction_proof.committable
            or type(backend_identity) is not BackendIdentity
            or self.db_backend_pid != transaction_proof.db_backend_pid
            or backend_identity.backend_pid != self.db_backend_pid
            or backend_identity.backend_start != self.db_backend_start
            or invocation_proof is None
            or invocation_proof.broker_id != transaction_proof.broker_id
            or invocation_proof.db_backend_pid != transaction_proof.db_backend_pid
            or type(helper_effect_ledger := self.helper_effect_ledger)
            is not HelperEffectLedgerEvidence
            or type(helper) is not InvocationHelperBroker
            or helper_effect_ledger.broker is not helper
            or not helper._effect_frozen
            or helper.settlement_proof is None
            or not helper.settlement_proof.committable
            or helper_effect_ledger.broker_id != invocation_proof.helper_broker_id
            or helper_effect_ledger.backend_id != invocation_proof.helper_backend_id
            or helper_effect_ledger.owner_pid != self.owner_pid
            or helper_effect_ledger.owner_thread is not self.owner_thread
            or type(backend) is not ProductionHelperBackend
            or type(store) is not PostgresTransactionHelperStore
            or store._transaction is not transaction
            or backend.apex_domain_id != self.apex_domain_id
            or len(self.entry_urls) != _TARGET_COUNT
            or len(set(self.entry_urls)) != _TARGET_COUNT
            or self.attempts_by_url
            != (_PROBES_PER_TARGET,) * _TARGET_COUNT
            or self.successes_by_url
            != (_PROBES_PER_TARGET,) * _TARGET_COUNT
            or self.phases
            != tuple(
                f"{checkpoint}_{index}"
                for checkpoint in _CHECKPOINTS
                for index in range(1, _TARGET_COUNT + 1)
            )
            or len(self.plan_identities) != len(self.phases)
            or type(self.trial_result) is not TrialEvidenceManifest
            or {item.entry for item in self.trial_result.items}
            != set(range(_TARGET_COUNT))
        ):
            raise ValueError("production qualification evidence is unavailable")


class ProductionQualificationController:
    """Exact private controller consumed by one rollback validation call."""

    __slots__ = (
        "_owner_pid",
        "_owner_thread",
        "_candidate_digest",
        "_apex_domain_id",
        "_entry_urls",
        "_scheduler",
        "_observer",
        "_slice_wall_seconds",
        "_bound",
        "_checkpoint_index",
        "_baseline_schedule",
        "_expected_commands",
        "_next_command",
        "_active",
        "_attempts",
        "_successes",
        "_records",
        "_evidence",
        "_observed",
        "_returned",
        "_claimed",
        "_aborted",
    )

    def __init__(
        self,
        *,
        expected_candidate_digest: str,
        expected_apex_domain_id: int,
        expected_entry_urls: Sequence[str],
        plan_scheduler: PlanScheduler,
        evidence_observer: EvidenceObserver,
        slice_wall_seconds: float,
    ) -> None:
        if (
            type(expected_candidate_digest) is not str
            or _DIGEST_RE.fullmatch(expected_candidate_digest) is None
            or type(expected_apex_domain_id) is not int
            or expected_apex_domain_id <= 0
            or not callable(plan_scheduler)
            or not callable(evidence_observer)
            or type(slice_wall_seconds) not in {int, float}
            or isinstance(slice_wall_seconds, bool)
            or not math.isfinite(float(slice_wall_seconds))
            or float(slice_wall_seconds) <= 0
        ):
            raise ValueError("production qualification controller is invalid")
        try:
            entry_urls = tuple(
                canonical_wire_url(url) for url in expected_entry_urls
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "production qualification controller is invalid"
            ) from exc
        if len(entry_urls) != _TARGET_COUNT or len(set(entry_urls)) != _TARGET_COUNT:
            raise ValueError("production qualification controller is invalid")

        self._owner_pid = os.getpid()
        self._owner_thread = current_thread()
        self._candidate_digest = expected_candidate_digest
        self._apex_domain_id = expected_apex_domain_id
        self._entry_urls = entry_urls
        self._scheduler = plan_scheduler
        self._observer = evidence_observer
        self._slice_wall_seconds = float(slice_wall_seconds)
        self._bound = False
        self._checkpoint_index = 0
        self._baseline_schedule: tuple[PlanIdentity, ...] | None = None
        self._expected_commands: list[tuple[str, PlanIdentity]] = []
        self._next_command = 0
        self._active: tuple[LinuxInvocation, str, PlanIdentity] | None = None
        self._attempts = {url: 0 for url in entry_urls}
        self._successes = {url: 0 for url in entry_urls}
        self._records: list[tuple[str, str, str, PlanIdentity]] = []
        self._evidence: QualificationPlanProbeEvidence | None = None
        self._observed = False
        self._returned = False
        self._claimed = False
        self._aborted = False

    def bind(
        self,
        *,
        candidate_digest: str,
        apex_domain_id: int | None,
        required_target_urls: tuple[str, ...],
    ) -> None:
        self._assert_owner()
        try:
            targets = tuple(canonical_wire_url(url) for url in required_target_urls)
        except (TypeError, ValueError) as exc:
            raise ProductionQualificationUnavailable(
                "production validation binding is unavailable"
            ) from exc
        if (
            self._bound
            or self._aborted
            or candidate_digest != self._candidate_digest
            or apex_domain_id != self._apex_domain_id
            or targets != self._entry_urls
        ):
            raise ProductionQualificationUnavailable(
                "production validation binding is unavailable"
            )
        self._bound = True

    def schedule_plan_routes(
        self,
        checkpoint: str,
        identities: tuple[PlanIdentity, ...],
    ) -> Sequence[PlanIdentity]:
        self._assert_active()
        if (
            self._checkpoint_index >= len(_CHECKPOINTS)
            or checkpoint != _CHECKPOINTS[self._checkpoint_index]
            or not identities
            or any(not _valid_plan_identity(identity) for identity in identities)
        ):
            raise ProductionQualificationUnavailable(
                "production plan schedule is unavailable"
            )
        scheduled = self._scheduler(checkpoint, identities)
        if (
            isinstance(scheduled, (str, bytes, bytearray))
            or not isinstance(scheduled, Sequence)
            or len(scheduled) != _TARGET_COUNT
            or any(
                type(identity) is not tuple or identity not in identities
                for identity in scheduled
            )
        ):
            raise ProductionQualificationUnavailable(
                "production plan schedule is unavailable"
            )
        normalized = tuple(scheduled)
        if (
            len(set(normalized)) != _TARGET_COUNT
            or len({identity[0] for identity in normalized}) != _TARGET_COUNT
            or len({identity[1] for identity in normalized}) != _TARGET_COUNT
            or (
                self._baseline_schedule is not None
                and normalized != self._baseline_schedule
            )
        ):
            raise ProductionQualificationUnavailable(
                "production plan schedule is unavailable"
            )
        if self._baseline_schedule is None:
            self._baseline_schedule = normalized
        self._expected_commands.extend(
            (f"{checkpoint}_{index}", identity)
            for index, identity in enumerate(normalized, start=1)
        )
        self._checkpoint_index += 1
        return normalized

    def open_plan_route(
        self,
        invocation: object,
        *,
        phase: str,
        plan_identity: PlanIdentity,
        required_target_urls: tuple[str, ...],
    ) -> float:
        self._assert_active()
        expected = (
            self._expected_commands[self._next_command]
            if self._next_command < len(self._expected_commands)
            else None
        )
        if (
            type(invocation) is not LinuxInvocation
            or self._active is not None
            or expected != (phase, plan_identity)
            or tuple(required_target_urls) != self._entry_urls
            or invocation._owner_pid != self._owner_pid
            or invocation._owner_thread is not self._owner_thread
            or invocation._contract.digest != self._candidate_digest
            or invocation._apex_domain_id != self._apex_domain_id
            or type(invocation._transaction) is not BrokeredTransaction
            or invocation._host_command_deadline is not None
        ):
            raise ProductionQualificationUnavailable(
                "production plan route is unavailable"
            )
        helper = invocation._helper
        backend = getattr(helper, "backend", None)
        store = getattr(backend, "store", None)
        if (
            type(helper) is not InvocationHelperBroker
            or type(backend) is not ProductionHelperBackend
            or type(store) is not PostgresTransactionHelperStore
            or store._transaction is not invocation._transaction
            or backend.apex_domain_id != self._apex_domain_id
        ):
            raise ProductionQualificationUnavailable(
                "production plan route is unavailable"
            )
        deadline = min(
            invocation._deadline,
            time.monotonic() + self._slice_wall_seconds,
        )
        try:
            helper.begin_host_command_slice(
                phase=phase,
                deadline=deadline,
                max_network_attempts=_SLICE_NETWORK_ATTEMPTS,
            )
        except BaseException as exc:
            raise ProductionQualificationUnavailable(
                "production plan route is unavailable"
            ) from exc
        invocation._host_command_deadline = deadline
        self._active = (invocation, phase, plan_identity)
        return self._slice_wall_seconds

    def close_plan_route(
        self,
        invocation: object,
        *,
        phase: str,
    ) -> None:
        self._assert_active()
        active = self._active
        if (
            active is None
            or active[0] is not invocation
            or active[1] != phase
            or type(invocation) is not LinuxInvocation
        ):
            self._invalidate()
            raise ProductionQualificationUnavailable(
                "production plan route did not finish"
            )
        self._active = None
        invocation._host_command_deadline = None
        helper = invocation._helper
        try:
            evidence = helper.finish_host_command_slice(phase=phase)
        except BaseException as exc:
            self._invalidate()
            raise ProductionQualificationUnavailable(
                "production plan route did not finish"
            ) from exc
        if (
            type(evidence) is not HelperCommandSliceEvidence
            or evidence.attempted_network_calls != _SLICE_NETWORK_ATTEMPTS
            or evidence.successful_network_calls != _SLICE_NETWORK_ATTEMPTS
            or len(evidence.network_urls) != 1
        ):
            self._invalidate()
            raise ProductionQualificationUnavailable(
                "production plan route evidence is unavailable"
            )
        try:
            url = canonical_wire_url(evidence.network_urls[0])
        except (TypeError, ValueError) as exc:
            self._invalidate()
            raise ProductionQualificationUnavailable(
                "production plan route evidence is unavailable"
            ) from exc
        group = _checkpoint_group(phase)
        if url not in self._entry_urls or any(
            recorded_group == group and recorded_url == url
            for _recorded_phase, recorded_group, recorded_url, _identity in (
                self._records
            )
        ):
            self._invalidate()
            raise ProductionQualificationUnavailable(
                "production plan route evidence is unavailable"
            )
        if group == _CHECKPOINTS[1]:
            initial_identity = next(
                (
                    recorded_identity
                    for _recorded_phase, recorded_group, recorded_url, recorded_identity in self._records
                    if recorded_group == _CHECKPOINTS[0] and recorded_url == url
                ),
                None,
            )
            if initial_identity != active[2]:
                self._invalidate()
                raise ProductionQualificationUnavailable(
                    "production plan route evidence is unavailable"
                )
        self._attempts[url] += 1
        self._successes[url] += 1
        if self._attempts[url] > _PROBES_PER_TARGET:
            self._invalidate()
            raise ProductionQualificationUnavailable(
                "production plan route evidence is unavailable"
            )
        self._records.append((phase, group, url, active[2]))
        self._next_command += 1

    def observe_settled(
        self,
        transaction: object,
        invocation: object,
        manifest: TrialEvidenceManifest | None,
    ) -> None:
        self._assert_active()
        expected_phases = tuple(phase for phase, _identity in self._expected_commands)
        phases = tuple(record[0] for record in self._records)
        if (
            self._observed
            or self._active is not None
            or self._checkpoint_index != len(_CHECKPOINTS)
            or self._next_command != len(self._expected_commands)
            or phases != expected_phases
            or len(phases) != len(_CHECKPOINTS) * _TARGET_COUNT
            or type(transaction) is not BrokeredTransaction
            or type(invocation) is not LinuxInvocation
            or type(manifest) is not TrialEvidenceManifest
        ):
            raise ProductionQualificationUnavailable(
                "production settled evidence is unavailable"
            )
        attempts = tuple(self._attempts[url] for url in self._entry_urls)
        successes = tuple(self._successes[url] for url in self._entry_urls)
        if (
            attempts != (_PROBES_PER_TARGET,) * _TARGET_COUNT
            or successes != (_PROBES_PER_TARGET,) * _TARGET_COUNT
            or invocation._transaction is not transaction
            or invocation._contract.digest != self._candidate_digest
            or invocation._apex_domain_id != self._apex_domain_id
            or transaction.phase is not BrokerPhase.SETTLED
        ):
            raise ProductionQualificationUnavailable(
                "production settled evidence is unavailable"
            )
        transaction_proof = transaction.assert_settled()
        backend_identity = transaction.backend_identity
        invocation_proof = invocation.settlement_proof
        helper = invocation._helper
        backend = getattr(helper, "backend", None)
        store = getattr(backend, "store", None)
        if (
            not transaction_proof.committable
            or type(backend_identity) is not BackendIdentity
            or backend_identity.backend_pid != transaction_proof.db_backend_pid
            or invocation_proof is None
            or invocation_proof.broker_id != transaction_proof.broker_id
            or invocation_proof.db_backend_pid != transaction_proof.db_backend_pid
            or type(helper) is not InvocationHelperBroker
            or type(backend) is not ProductionHelperBackend
            or type(store) is not PostgresTransactionHelperStore
            or store._transaction is not transaction
            or backend.apex_domain_id != self._apex_domain_id
        ):
            raise ProductionQualificationUnavailable(
                "production settled evidence is unavailable"
            )
        try:
            ledger = helper.freeze_host_effect_ledger()
        except BaseException as exc:
            raise ProductionQualificationUnavailable(
                "production settled evidence is unavailable"
            ) from exc
        evidence = QualificationPlanProbeEvidence(
            invocation=invocation,
            transaction=transaction,
            candidate_digest=self._candidate_digest,
            apex_domain_id=self._apex_domain_id,
            entry_urls=self._entry_urls,
            attempts_by_url=attempts,
            successes_by_url=successes,
            phases=phases,
            plan_identities=tuple(record[3] for record in self._records),
            trial_result=manifest,
            helper_effect_ledger=ledger,
            db_backend_pid=backend_identity.backend_pid,
            db_backend_start=backend_identity.backend_start,
            owner_pid=self._owner_pid,
            owner_thread=self._owner_thread,
            issuer=_EVIDENCE_ISSUER,
        )
        self._observer(transaction, invocation, evidence)
        self._evidence = evidence
        self._observed = True

    def validation_returned(self) -> None:
        self._assert_owner()
        if (
            self._aborted
            or not self._observed
            or self._evidence is None
            or self._returned
            or self._claimed
            or not self._rollback_proof_is_claimable(self._evidence)
        ):
            self.abort()
            raise ProductionQualificationUnavailable(
                "production validation proof is unavailable"
            )
        self._returned = True

    def abort(self) -> None:
        self._assert_owner()
        self._invalidate()

    def claim_proof(self) -> QualificationPlanProbeEvidence:
        self._assert_owner()
        evidence = self._evidence
        if (
            self._aborted
            or not self._returned
            or self._claimed
            or evidence is None
            or not self._rollback_proof_is_claimable(evidence)
        ):
            self.abort()
            raise ProductionQualificationUnavailable(
                "production validation proof is unavailable"
            )
        self._claimed = True
        self._evidence = None
        return evidence

    def _assert_owner(self) -> None:
        if self._owner_pid != os.getpid() or self._owner_thread is not current_thread():
            raise ProductionQualificationUnavailable(
                "production validation owner changed"
            )

    def _assert_active(self) -> None:
        self._assert_owner()
        if (
            not self._bound
            or self._aborted
            or self._returned
            or self._claimed
        ):
            raise ProductionQualificationUnavailable(
                "production validation controller is unavailable"
            )

    def _rollback_proof_is_claimable(
        self,
        evidence: QualificationPlanProbeEvidence,
    ) -> bool:
        if type(evidence) is not QualificationPlanProbeEvidence:
            return False
        transaction = evidence.transaction
        invocation = evidence.invocation
        if (
            type(transaction) is not BrokeredTransaction
            or type(invocation) is not LinuxInvocation
            or evidence.owner_pid != self._owner_pid
            or evidence.owner_thread is not self._owner_thread
            or evidence.candidate_digest != self._candidate_digest
            or evidence.apex_domain_id != self._apex_domain_id
            or evidence.entry_urls != self._entry_urls
            or transaction.state is not TransactionState.ROLLED_BACK
            or transaction.phase is not BrokerPhase.TERMINAL
        ):
            return False
        backend_end = transaction.backend_end_proof
        invocation_proof = invocation.settlement_proof
        return bool(
            type(backend_end) is BackendEndProof
            and backend_end.backend_absent
            and backend_end.backend_pid == evidence.db_backend_pid
            and backend_end.backend_start == evidence.db_backend_start
            and invocation_proof is not None
            and invocation_proof.cgroup_empty
            and invocation_proof.child_reaped
        )

    def _invalidate(self) -> None:
        active, self._active = self._active, None
        if active is not None:
            invocation, phase, _identity = active
            invocation._host_command_deadline = None
            helper = getattr(invocation, "_helper", None)
            if type(helper) is InvocationHelperBroker:
                try:
                    helper.finish_host_command_slice(phase=phase)
                except BaseException:
                    pass
        self._aborted = True
        self._evidence = None


def _valid_plan_identity(identity: object) -> bool:
    return bool(
        type(identity) is tuple
        and len(identity) == 3
        and type(identity[0]) is int
        and identity[0] > 0
        and type(identity[1]) is str
        and identity[1]
        and type(identity[2]) is int
        and identity[2] > 0
    )


def _checkpoint_group(phase: str) -> str:
    for checkpoint in _CHECKPOINTS:
        if phase.startswith(f"{checkpoint}_"):
            return checkpoint
    raise ProductionQualificationUnavailable(
        "production plan route evidence is unavailable"
    )


__all__ = [
    "ProductionQualificationController",
    "ProductionQualificationUnavailable",
    "QualificationPlanProbeEvidence",
]
