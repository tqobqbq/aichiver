"""Crash-recoverable deletion of one non-default Site-AI package.

Deletion is a database-backed saga, not a cascade.  A durable ``fencing`` job
first closes every supported workflow/binding entry point.  Once conflicting
apex workflows have settled, their replacement bindings are stored in
``pending_site_ai_package_id`` and the job advances to ``draining``.  Only
after package execution leases have drained does one final short transaction
switch every binding and remove the coordination/package rows.

The delete job's otherwise-unused ``review_instruction`` stores the canonical,
bounded apex-to-replacement intent.  This lets a reconciler recover choices
made by the initiating request before any pending bindings have been written.

Methods on :class:`PackageDeleteStore` flush but never commit.  This keeps the
transaction boundary explicit and makes the store useful to both the online
coordinator and a startup reconciler.  Filesystem/Git cleanup, runtime drain,
and snapshot verification are deliberately injected and never run while a DB
row transaction is held.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
import math
from pathlib import Path
import time
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from webarchiver.integer_limits import SIGNED_INT32_MAX
from webarchiver.route_packages.gates import (
    ExecutionGateQuarantine,
    GateBackend,
    GateKey,
    GateLease,
)
from webarchiver.site_ai.candidate_store import CandidateStore
from webarchiver.site_ai.authoring_process_resources import (
    AuthoringProcessResourceError,
    settle_package_authoring_cgroups,
)
from webarchiver.site_ai.delete_intent import (
    decode_replacement_intent as _decode_replacement_intent,
    encode_replacement_intent as _encode_replacement_intent,
)
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.workflow_state import (
    JobSnapshot,
    OP_DELETE,
    STATE_DRAINING,
    STATE_FENCING,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
    job_snapshot,
    require_package_id,
)
from webarchiver.site_ai.workflow_store import (
    WorkflowModels,
    default_workflow_models,
    require_package_not_reserved_for_delete,
)


class PackageDeleteError(RuntimeError):
    """Base class for package-delete coordination failures."""


class DeleteConflictsRemain(WorkflowConflict):
    """Apex/package workflows must finish their own cleanup before rebinding."""

    def __init__(self, job_ids: Sequence[int]) -> None:
        self.job_ids = tuple(sorted(set(int(value) for value in job_ids)))
        super().__init__(
            "conflicting Site-AI jobs remain: "
            + ", ".join(str(value) for value in self.job_ids)
        )


class DeleteDrainUnavailable(PackageDeleteError):
    """The package execution gates could not be drained reliably."""


class DeleteOutcomeIndeterminate(PackageDeleteError):
    """The final database outcome could not be proved after a failure."""


class DeleteCleanupPending(PackageDeleteError):
    """The database deletion committed but unreachable package assets remain."""

    def __init__(self, ticket: DeleteTicket) -> None:
        self.ticket = ticket
        super().__init__(
            f"package {ticket.package_id} was deleted but asset cleanup is pending"
        )


@dataclass(frozen=True, slots=True)
class DeleteTicket:
    """Stable identity needed to resume any pre-commit delete phase."""

    job_id: int
    package_id: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.job_id, bool)
            or not isinstance(self.job_id, int)
            or self.job_id <= 0
        ):
            raise WorkflowInvariantError("delete job id must be positive")
        require_package_id(self.package_id)


DeleteTicketVerifier = Callable[[DeleteTicket], None]


@dataclass(frozen=True, slots=True)
class DeleteFence:
    ticket: DeleteTicket
    job: JobSnapshot
    took_over_writer: bool


@dataclass(frozen=True, slots=True)
class ApexReplacement:
    apex_domain_id: int
    package_id: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.apex_domain_id, bool)
            or not isinstance(self.apex_domain_id, int)
            or self.apex_domain_id <= 0
        ):
            raise WorkflowInvariantError("replacement apex id must be positive")
        require_package_id(self.package_id, allow_default=True)


@dataclass(frozen=True, slots=True)
class DeletePlan:
    ticket: DeleteTicket
    replacements: tuple[ApexReplacement, ...]

    @property
    def replacement_package_ids(self) -> tuple[int, ...]:
        return tuple(sorted({item.package_id for item in self.replacements}))

    @property
    def package_gate_ids(self) -> tuple[int, ...]:
        return tuple(sorted({self.ticket.package_id, *self.replacement_package_ids}))

    def as_mapping(self) -> dict[int, int]:
        return {item.apex_domain_id: item.package_id for item in self.replacements}


@dataclass(frozen=True, slots=True)
class DeleteOutcome:
    ticket: DeleteTicket
    replacements: tuple[ApexReplacement, ...]
    already_committed: bool = False


@dataclass(frozen=True, slots=True)
class DeleteReconcileFailure:
    ticket: DeleteTicket
    error: BaseException


@dataclass(frozen=True, slots=True)
class DeleteReconcileReport:
    visited: tuple[DeleteTicket, ...]
    outcomes: tuple[DeleteOutcome, ...]
    failures: tuple[DeleteReconcileFailure, ...]


class PackageDeleteAssets(Protocol):
    """Idempotent cleanup outside database transactions."""

    def discard_superseded_workflow(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        """Remove candidate/publishing/base assets of a taken-over writer."""

        ...

    def discard_deleted_package(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        """Remove every runtime/ref/source asset belonging to the package."""

        ...


class PackageSnapshotVerifier(Protocol):
    """Verify an active replacement has a usable immutable snapshot."""

    def require_available(self, package_id: int) -> None: ...


class ReleaseSnapshotVerifier:
    """Use the immutable runtime store as the replacement snapshot authority."""

    def __init__(self, releases: PackageReleaseStore) -> None:
        self.releases = releases

    def require_available(self, package_id: int) -> None:
        self.releases.current(package_id)


class StoredPackageDeleteAssets:
    """Idempotent cleanup fenced by fresh durable ticket ownership."""

    def __init__(
        self,
        *,
        repository: PackageRepository,
        releases: PackageReleaseStore,
        candidates: CandidateStore,
        authoring_cgroup_root: str | Path | None = None,
        authoring_cleanup_seconds: float = 5.0,
        authoring_cleanup_failed: Callable[[BaseException], None] | None = None,
    ) -> None:
        if releases.repository.layout != repository.layout:
            raise ValueError("repository and release store must share one backend")
        if candidates.root != repository.layout.candidates:
            raise ValueError("candidate and package stores must share one layout")
        self.repository = repository
        self.releases = releases
        self.candidates = candidates
        self.authoring_cgroup_root = authoring_cgroup_root
        if (
            isinstance(authoring_cleanup_seconds, bool)
            or not isinstance(authoring_cleanup_seconds, (int, float))
            or not math.isfinite(float(authoring_cleanup_seconds))
            or authoring_cleanup_seconds <= 0
        ):
            raise ValueError("authoring cleanup seconds must be positive")
        if authoring_cleanup_failed is not None and not callable(
            authoring_cleanup_failed
        ):
            raise TypeError("authoring cleanup failure callback must be callable")
        self.authoring_cleanup_seconds = float(authoring_cleanup_seconds)
        self.authoring_cleanup_failed = authoring_cleanup_failed

    def discard_superseded_workflow(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        with package_asset_lock(
            self.repository.layout,
            ticket.package_id,
        ) as lease:
            lease.validate()
            verify_ticket(ticket)
            lease.validate()
            self._settle_authoring(ticket.package_id)
            lease.validate()
            self.repository.ensure()
            self.repository.delete_job_refs(ticket.package_id, str(ticket.job_id))
            self.candidates.discard_job(
                ticket.job_id,
                expected_package_id=ticket.package_id,
            )
            lease.validate()

    def discard_deleted_package(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket: DeleteTicketVerifier,
    ) -> None:
        with package_asset_lock(
            self.repository.layout,
            ticket.package_id,
        ) as lease:
            lease.validate()
            verify_ticket(ticket)
            lease.validate()
            self._settle_authoring(ticket.package_id)
            lease.validate()
            self.repository.ensure()
            pointer = self.releases.pointer_commit(ticket.package_id)
            if pointer is not None:
                self.releases.clear_pointer(
                    ticket.package_id,
                    expected_commit=pointer,
                )
            accepted = self.repository.accepted_commit(ticket.package_id)
            if accepted is not None:
                self.repository.delete_accepted(
                    ticket.package_id,
                    expected=accepted,
                )
            self.repository.delete_job_refs(ticket.package_id, str(ticket.job_id))
            self.releases.discard_package(ticket.package_id)
            self.candidates.discard_job(
                ticket.job_id,
                expected_package_id=ticket.package_id,
            )
            lease.validate()

    def _settle_authoring(self, package_id: int) -> None:
        root = self.authoring_cgroup_root
        if root is None:
            return
        try:
            settle_package_authoring_cgroups(
                root,
                package_id,
                deadline=time.monotonic() + self.authoring_cleanup_seconds,
            )
        except AuthoringProcessResourceError as failure:
            callback = self.authoring_cleanup_failed
            if callback is not None:
                callback(failure)
            raise DeleteDrainUnavailable(
                "package authoring processes did not settle reliably"
            ) from failure


class PackageDrainer(Protocol):
    """Close new frames and wait for admitted frames to finish."""

    def drain(
        self,
        package_ids: Sequence[int],
    ) -> AbstractContextManager[None]: ...


class GatePackageDrainer:
    """Acquire package execution gates exclusively in ascending ID order."""

    def __init__(
        self,
        backend: GateBackend,
        *,
        timeout: float | None = None,
        quarantine: ExecutionGateQuarantine | None = None,
    ) -> None:
        self.backend = backend
        self.timeout = timeout
        self.quarantine = quarantine

    @contextmanager
    def drain(self, package_ids: Sequence[int]) -> Iterator[None]:
        normalized = tuple(
            sorted(
                {require_package_id(value, allow_default=True) for value in package_ids}
            )
        )
        leases: list[GateLease] = []
        body_failure: BaseException | None = None
        try:
            for package_id in normalized:
                lease = self.backend.acquire_exclusive(
                    GateKey.package_generation(package_id),
                    timeout=self.timeout,
                )
                if lease is None:
                    raise DeleteDrainUnavailable(
                        f"package {package_id} did not drain before the deadline"
                    )
                leases.append(lease)
            yield
        except BaseException as failure:
            body_failure = failure

        release_failures: list[BaseException] = []
        for lease in reversed(leases):
            try:
                lease.release()
            except BaseException as failure:
                release_failures.append(failure)
                if self.quarantine is not None:
                    self.quarantine.poison(failure)
                    self.quarantine.hold(lease)

        if release_failures:
            failures = (
                release_failures
                if body_failure is None
                else [body_failure, *release_failures]
            )
            raise BaseExceptionGroup("package drain cleanup failed", failures)
        if body_failure is not None:
            raise body_failure.with_traceback(body_failure.__traceback__)


class PackageDeleteStore:
    """Transactional database phases of the package deletion saga."""

    def __init__(
        self,
        db: Session,
        *,
        models: WorkflowModels | None = None,
    ) -> None:
        self.db = db
        self.models = models or default_workflow_models()

    def fence(
        self,
        package_id: int,
        replacements: Mapping[int, int] | None = None,
    ) -> DeleteFence:
        """Create or take over the target's sole writer as a durable fence."""

        package_id = require_package_id(package_id)
        requested_intent = (
            None
            if replacements is None
            else _encode_replacement_intent(replacements, package_id)
        )
        requested = (
            {}
            if requested_intent is None
            else _decode_replacement_intent(requested_intent, package_id)
        )
        initial_intent = requested_intent if requested_intent is not None else "{}"
        # Package zero is the permanent bootstrap row and doubles as a short
        # database mutex for delete-fence creation.  Different targets must
        # not be fenced concurrently into a cross-delete cycle.
        self._lock_one(self.models.package, 0, "package")
        packages = {
            locked_id: self._lock_one(self.models.package, locked_id, "package")
            for locked_id in sorted({package_id, *requested.values()} - {0})
        }
        package = packages[package_id]
        if package.is_active not in {True, False}:
            raise WorkflowInvariantError("delete target has an unknown package status")
        for replacement_package_id in sorted(set(requested.values()) - {0}):
            if packages[replacement_package_id].is_active is not True:
                raise WorkflowConflict(
                    f"replacement package {replacement_package_id} is not active"
                )
        preliminary_jobs = self._target_jobs(package_id, lock=False)
        if len(preliminary_jobs) > 1:
            raise WorkflowConflict("package writer ownership is not unique")
        own_delete_job_id = (
            int(preliminary_jobs[0].id)
            if preliminary_jobs and preliminary_jobs[0].operation == OP_DELETE
            else None
        )
        require_package_not_reserved_for_delete(
            self.db,
            self.models,
            package_id,
            excluding_job_id=own_delete_job_id,
        )
        references = self._reference_rows(package_id, lock=True)
        reference_apex_ids = {int(apex.id) for apex in references}
        if own_delete_job_id is None and reference_apex_ids:
            apex_jobs = list(
                self.db.execute(
                    select(self.models.job)
                    .where(self.models.job.apex_domain_id.in_(reference_apex_ids))
                    .order_by(self.models.job.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).scalars()
            )
            snapshots = [job_snapshot(row) for row in apex_jobs]
            jobs_by_apex: dict[int, list[JobSnapshot]] = {}
            for snapshot in snapshots:
                assert snapshot.apex_domain_id is not None
                jobs_by_apex.setdefault(snapshot.apex_domain_id, []).append(snapshot)
            for apex in references:
                apex_id = int(apex.id)
                pending = _optional_int(apex.pending_site_ai_package_id)
                owners = jobs_by_apex.get(apex_id, [])
                if bool(apex.site_ai_package_waiting):
                    if len(owners) != 1 or owners[0].target_package_id != pending:
                        raise WorkflowInvariantError(
                            f"apex {apex_id} waiting state has no unique owning workflow"
                        )
                elif pending is not None:
                    raise WorkflowInvariantError(
                        f"idle apex {apex_id} unexpectedly has a pending package"
                    )
            cross_target = [
                snapshot
                for snapshot in snapshots
                if snapshot.target_package_id != package_id
            ]
            if cross_target:
                raise DeleteConflictsRemain(
                    [snapshot.job_id for snapshot in cross_target]
                )
        for replacement_package_id in sorted(set(requested.values()) - {0}):
            if self._target_jobs(replacement_package_id, lock=False):
                raise WorkflowConflict(
                    f"replacement package {replacement_package_id} "
                    "has an unfinished writer"
                )
        overlaps = self._overlapping_delete_jobs(
            package_id,
            excluding_job_id=own_delete_job_id,
        )
        if overlaps:
            raise WorkflowConflict(
                "package references are already coordinated by another deletion"
            )
        jobs = self._target_jobs(package_id, lock=True)
        if [int(row.id) for row in jobs] != [
            int(row.id) for row in preliminary_jobs
        ]:
            raise WorkflowConflict("package writer changed during delete fencing")

        took_over = False
        if jobs:
            row = jobs[0]
            job_snapshot(row)
            if row.operation == OP_DELETE:
                if row.state not in {STATE_FENCING, STATE_DRAINING}:
                    raise WorkflowInvariantError(
                        "delete job has an invalid coordination state"
                    )
                stored_intent = _decode_replacement_intent(
                    row.review_instruction,
                    package_id,
                )
                if (
                    requested_intent is not None
                    and requested != stored_intent
                ):
                    if row.state != STATE_FENCING:
                        raise WorkflowConflict(
                            "replacement choices differ from the durable delete intent"
                        )
                    row.review_instruction = requested_intent
                    row.claim_epoch = _next_claim_epoch(row.claim_epoch)
            else:
                took_over = True
                old_operation = row.operation
                old_state = row.state
                old_epoch = int(row.claim_epoch)
                result = self.db.execute(
                    update(self.models.job)
                    .where(
                        self.models.job.id == int(row.id),
                        self.models.job.target_package_id == package_id,
                        self.models.job.operation == old_operation,
                        self.models.job.state == old_state,
                        self.models.job.claim_epoch == old_epoch,
                    )
                    .values(
                        operation=OP_DELETE,
                        state=STATE_FENCING,
                        review_instruction=initial_intent,
                        candidate_digest=None,
                        claim_owner=None,
                        claim_epoch=_next_claim_epoch(old_epoch),
                        claim_expires_at=None,
                    )
                    .execution_options(synchronize_session=False)
                )
                if result.rowcount != 1:
                    raise WorkflowConflict(
                        "package writer changed before delete takeover"
                    )
                self.db.flush()
                row = self._lock_one(self.models.job, int(row.id), "job")
        else:
            row = self.models.job(
                apex_domain_id=None,
                target_package_id=package_id,
                operation=OP_DELETE,
                state=STATE_FENCING,
                review_instruction=initial_intent,
                candidate_digest=None,
                claim_owner=None,
                # Epoch one is the first durable delete fence.  It also makes
                # an accidentally retained epoch-zero worker stale.
                claim_epoch=1,
                claim_expires_at=None,
            )
            self.db.add(row)
            self.db.flush()

        package.is_active = False
        self.db.flush()
        snapshot = job_snapshot(row)
        return DeleteFence(
            ticket=DeleteTicket(snapshot.job_id, package_id),
            job=snapshot,
            took_over_writer=took_over,
        )

    def get_delete(self, ticket: DeleteTicket) -> JobSnapshot:
        row = self.db.execute(
            select(self.models.job)
            .where(self.models.job.id == ticket.job_id)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is None:
            raise WorkflowNotFound(f"Site-AI delete job {ticket.job_id} does not exist")
        self._require_delete_row(row, ticket)
        _decode_replacement_intent(row.review_instruction, ticket.package_id)
        return job_snapshot(row)

    def replacement_intent(self, ticket: DeleteTicket) -> dict[int, int]:
        """Return the durable explicit choices; omitted apexes default to zero."""

        job = self.get_delete(ticket)
        return _decode_replacement_intent(
            job.review_instruction,
            ticket.package_id,
        )

    def find_ticket(self, package_id: int) -> DeleteTicket | None:
        package_id = require_package_id(package_id)
        rows = list(
            self.db.execute(
                select(self.models.job)
                .where(
                    self.models.job.target_package_id == package_id,
                    self.models.job.operation == OP_DELETE,
                )
                .order_by(self.models.job.id)
                .execution_options(populate_existing=True)
            )
            .scalars()
        )
        if len(rows) > 1:
            raise WorkflowInvariantError("package has multiple delete coordinators")
        if not rows:
            return None
        snapshot = job_snapshot(rows[0])
        _decode_replacement_intent(
            snapshot.review_instruction,
            snapshot.target_package_id,
        )
        return DeleteTicket(snapshot.job_id, package_id)

    def list_delete_tickets(self) -> tuple[DeleteTicket, ...]:
        rows = (
            self.db.execute(
                select(self.models.job)
                .where(self.models.job.operation == OP_DELETE)
                .order_by(self.models.job.target_package_id, self.models.job.id)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        tickets: list[DeleteTicket] = []
        seen: set[int] = set()
        for row in rows:
            snapshot = job_snapshot(row)
            assert snapshot.target_package_id is not None
            normalized = snapshot.target_package_id
            _decode_replacement_intent(snapshot.review_instruction, normalized)
            if normalized in seen:
                raise WorkflowInvariantError("package has multiple delete coordinators")
            seen.add(normalized)
            tickets.append(DeleteTicket(snapshot.job_id, normalized))
        return tuple(tickets)

    def conflicting_jobs(self, ticket: DeleteTicket) -> tuple[JobSnapshot, ...]:
        self.get_delete(ticket)
        apex_ids = self._reference_apex_ids(ticket.package_id)
        predicate = self.models.job.target_package_id == ticket.package_id
        if apex_ids:
            predicate = or_(
                predicate,
                self.models.job.apex_domain_id.in_(apex_ids),
            )
        rows = (
            self.db.execute(
                select(self.models.job)
                .where(
                    self.models.job.id != ticket.job_id,
                    predicate,
                )
                .order_by(self.models.job.id)
                .execution_options(populate_existing=True)
            )
            .scalars()
            .all()
        )
        return tuple(job_snapshot(row) for row in rows)

    def plan_replacements(
        self,
        ticket: DeleteTicket,
    ) -> DeletePlan:
        """Persist the complete replacement intent and enter ``draining``."""

        preliminary = self.get_delete(ticket)
        requested = _decode_replacement_intent(
            preliminary.review_instruction,
            ticket.package_id,
        )
        if preliminary.state == STATE_DRAINING:
            plan = self.read_plan(ticket)
            _require_requested_plan_matches(plan, requested)
            return plan
        if preliminary.state != STATE_FENCING:
            raise WorkflowConflict("delete job is not fencing")

        # Read an optimistic reference set only to determine the package lock
        # set.  The authoritative set is locked and compared below.
        optimistic = self._reference_rows(ticket.package_id, lock=False)
        current_ids = {
            int(row.id)
            for row in optimistic
            if int(row.site_ai_package_id) == ticket.package_id
        }
        unknown = set(requested) - current_ids
        if unknown:
            raise WorkflowInvariantError(
                "replacement mapping contains an apex not currently bound to target"
            )
        desired = {
            apex_id: requested.get(apex_id, 0)
            for apex_id in current_ids
        }
        package_ids = {ticket.package_id, *desired.values()}

        packages = {
            package_id: self._lock_one(self.models.package, package_id, "package")
            for package_id in sorted(package_ids)
        }
        if packages[ticket.package_id].is_active is not False:
            raise WorkflowConflict("delete target is no longer fenced")
        for replacement in sorted(set(desired.values())):
            if packages[replacement].is_active is not True:
                raise WorkflowConflict(
                    f"replacement package {replacement} is not active"
                )
            if self._target_jobs(replacement, lock=False):
                raise WorkflowConflict(
                    f"replacement package {replacement} has an unfinished writer"
                )

        rows = self._reference_rows(ticket.package_id, lock=True)
        locked_ids = {int(row.id) for row in rows}
        if locked_ids != {int(row.id) for row in optimistic}:
            raise WorkflowConflict(
                "package reference set changed during delete planning"
            )
        row = self._lock_one(self.models.job, ticket.job_id, "job")
        self._require_delete_row(row, ticket, state=STATE_FENCING)
        locked_requested = _decode_replacement_intent(
            row.review_instruction,
            ticket.package_id,
        )
        if (
            locked_requested != requested
            or int(row.claim_epoch) != preliminary.claim_epoch
        ):
            raise WorkflowConflict(
                "replacement intent changed during delete planning"
            )

        conflicts = self._conflicting_job_rows(ticket, locked_ids, lock=True)
        if conflicts:
            raise DeleteConflictsRemain([int(item.id) for item in conflicts])

        # The writer taken over by the delete may have selected target only as
        # this apex's pending candidate.  Once its external candidate is gone,
        # release that binding and retain the same row as a package-wide job.
        origin_id = _optional_int(row.apex_domain_id)
        if origin_id is not None:
            origin = next(
                (item for item in rows if int(item.id) == origin_id),
                None,
            )
            if origin is None:
                row.apex_domain_id = None
            elif int(origin.site_ai_package_id) != ticket.package_id:
                if origin.pending_site_ai_package_id != ticket.package_id:
                    raise WorkflowConflict(
                        "delete coordinator origin no longer references target"
                    )
                origin.pending_site_ai_package_id = None
                origin.site_ai_package_waiting = False
                row.apex_domain_id = None

        plan_items: list[ApexReplacement] = []
        for apex in rows:
            apex_id = int(apex.id)
            if int(apex.site_ai_package_id) != ticket.package_id:
                if apex_id == origin_id:
                    continue
                raise WorkflowConflict(
                    "orphan pending target must be settled by its owning workflow"
                )
            if apex.pending_site_ai_package_id is not None and not (
                apex_id == origin_id
                and apex.pending_site_ai_package_id == ticket.package_id
            ):
                raise WorkflowConflict(
                    "current target apex has an unowned pending binding"
                )
            replacement = desired[apex_id]
            if replacement == ticket.package_id:
                raise WorkflowInvariantError(
                    "delete replacement cannot be the target package"
                )
            apex.pending_site_ai_package_id = replacement
            apex.site_ai_package_waiting = True
            plan_items.append(ApexReplacement(apex_id, replacement))

        # Recheck for references that appeared after the optimistic scan.  All
        # supported binders lock/check the target fence, so a difference is a
        # stale caller or an out-of-band writer and must fail closed.
        self.db.flush()
        final_ids = set(self._reference_apex_ids(ticket.package_id))
        expected_final_ids = {item.apex_domain_id for item in plan_items}
        if final_ids != expected_final_ids:
            raise WorkflowConflict("package reference set changed before drain intent")

        cas = self.db.execute(
            update(self.models.job)
            .where(
                self.models.job.id == ticket.job_id,
                self.models.job.target_package_id == ticket.package_id,
                self.models.job.operation == OP_DELETE,
                self.models.job.state == STATE_FENCING,
                self.models.job.claim_epoch == int(row.claim_epoch),
                self.models.job.review_instruction == row.review_instruction,
            )
            .values(
                state=STATE_DRAINING,
                apex_domain_id=None,
                candidate_digest=None,
                claim_owner=None,
                claim_expires_at=None,
            )
            .execution_options(synchronize_session=False)
        )
        if cas.rowcount != 1:
            raise WorkflowConflict("delete fence changed before drain intent")
        self.db.flush()
        return DeletePlan(
            ticket=ticket,
            replacements=tuple(
                sorted(plan_items, key=lambda item: item.apex_domain_id)
            ),
        )

    def read_plan(self, ticket: DeleteTicket) -> DeletePlan:
        job = self.get_delete(ticket)
        if job.state != STATE_DRAINING:
            raise WorkflowConflict("delete replacement intent is not durable yet")
        rows = self._reference_rows(ticket.package_id, lock=False)
        items: list[ApexReplacement] = []
        for apex in rows:
            if int(apex.site_ai_package_id) != ticket.package_id:
                raise WorkflowInvariantError(
                    "draining delete still has a pending target reference"
                )
            pending = _optional_int(apex.pending_site_ai_package_id)
            if pending is None or pending == ticket.package_id:
                raise WorkflowInvariantError(
                    "draining delete has an invalid replacement intent"
                )
            if not bool(apex.site_ai_package_waiting):
                raise WorkflowInvariantError(
                    "draining replacement is missing its waiting fence"
                )
            items.append(ApexReplacement(int(apex.id), pending))
        return DeletePlan(
            ticket=ticket,
            replacements=tuple(sorted(items, key=lambda item: item.apex_domain_id)),
        )

    def finalize(
        self,
        plan: DeletePlan,
        *,
        verified_replacement_package_ids: Sequence[int],
    ) -> DeleteOutcome:
        """Atomically switch all bindings, then delete the job and package."""

        ticket = plan.ticket
        expected = plan.as_mapping()
        verified = {
            require_package_id(value, allow_default=True)
            for value in verified_replacement_package_ids
        }
        if verified != set(expected.values()):
            raise WorkflowInvariantError(
                "the complete replacement snapshot set was not verified"
            )

        package_ids = sorted({ticket.package_id, *verified})
        packages = {
            package_id: self._lock_one(self.models.package, package_id, "package")
            for package_id in package_ids
        }
        apex_rows = {
            apex_id: self._lock_one(self.models.apex, apex_id, "apex")
            for apex_id in sorted(expected)
        }
        row = self._lock_one(self.models.job, ticket.job_id, "job")
        self._require_delete_row(row, ticket, state=STATE_DRAINING)
        durable_intent = _decode_replacement_intent(
            row.review_instruction,
            ticket.package_id,
        )
        _require_requested_plan_matches(plan, durable_intent)
        if packages[ticket.package_id].is_active is not False:
            raise WorkflowConflict("delete target is no longer updating")
        for replacement in sorted(verified):
            if replacement == ticket.package_id:
                raise WorkflowInvariantError(
                    "delete replacement cannot be the target package"
                )
            if packages[replacement].is_active is not True:
                raise WorkflowConflict(
                    f"replacement package {replacement} is no longer active"
                )

        references = self._reference_rows(ticket.package_id, lock=True)
        if {int(apex.id) for apex in references} != set(expected):
            raise WorkflowConflict("package reference set changed while draining")
        conflicts = self._conflicting_job_rows(
            ticket,
            set(expected),
            lock=True,
        )
        if conflicts:
            raise DeleteConflictsRemain([int(item.id) for item in conflicts])

        for apex_id, replacement in sorted(expected.items()):
            apex = apex_rows[apex_id]
            if (
                int(apex.site_ai_package_id) != ticket.package_id
                or apex.pending_site_ai_package_id != replacement
                or not bool(apex.site_ai_package_waiting)
            ):
                raise WorkflowConflict(
                    f"apex {apex_id} replacement intent changed while draining"
                )
            apex.site_ai_package_id = replacement
            apex.pending_site_ai_package_id = None
            apex.site_ai_package_waiting = False

        self.db.delete(row)
        self.db.flush()
        self.db.delete(packages[ticket.package_id])
        self.db.flush()
        return DeleteOutcome(
            ticket=ticket,
            replacements=plan.replacements,
        )

    def deletion_committed(self, ticket: DeleteTicket) -> bool:
        package = self.db.get(self.models.package, ticket.package_id)
        job = self.db.get(self.models.job, ticket.job_id)
        if package is None and job is None:
            return True
        if package is not None and job is not None:
            self._require_delete_row(job, ticket)
            return False
        raise DeleteOutcomeIndeterminate(
            "package and delete job disagree after settlement"
        )

    def _target_jobs(self, package_id: int, *, lock: bool) -> list[Any]:
        statement = (
            select(self.models.job)
            .where(self.models.job.target_package_id == package_id)
            .order_by(self.models.job.id)
        )
        if lock:
            statement = statement.with_for_update()
        return list(
            self.db.execute(
                statement.execution_options(populate_existing=True)
            ).scalars()
        )

    def _reference_rows(self, package_id: int, *, lock: bool) -> list[Any]:
        statement = (
            select(self.models.apex)
            .where(
                or_(
                    self.models.apex.site_ai_package_id == package_id,
                    self.models.apex.pending_site_ai_package_id == package_id,
                )
            )
            .order_by(self.models.apex.id)
        )
        if lock:
            statement = statement.with_for_update()
        return list(
            self.db.execute(
                statement.execution_options(populate_existing=True)
            ).scalars()
        )

    def _reference_apex_ids(self, package_id: int) -> tuple[int, ...]:
        return tuple(
            int(row.id) for row in self._reference_rows(package_id, lock=False)
        )

    def _conflicting_job_rows(
        self,
        ticket: DeleteTicket,
        apex_ids: set[int],
        *,
        lock: bool,
    ) -> list[Any]:
        predicate = self.models.job.target_package_id == ticket.package_id
        if apex_ids:
            predicate = or_(predicate, self.models.job.apex_domain_id.in_(apex_ids))
        statement = (
            select(self.models.job)
            .where(self.models.job.id != ticket.job_id, predicate)
            .order_by(self.models.job.id)
        )
        if lock:
            statement = statement.with_for_update()
        return list(
            self.db.execute(
                statement.execution_options(populate_existing=True)
            ).scalars()
        )

    def _overlapping_delete_jobs(
        self,
        package_id: int,
        *,
        excluding_job_id: int | None,
    ) -> tuple[int, ...]:
        """Find another delete saga touching this package's reference set."""

        references = self._reference_rows(package_id, lock=True)
        apex_ids = {int(apex.id) for apex in references}
        related_packages = {
            package
            for apex in references
            for package in (
                int(apex.site_ai_package_id),
                _optional_int(apex.pending_site_ai_package_id),
            )
            if package is not None and package != package_id
        }
        predicates = []
        if apex_ids:
            predicates.append(self.models.job.apex_domain_id.in_(apex_ids))
        if related_packages:
            predicates.append(
                self.models.job.target_package_id.in_(related_packages)
            )
        if not predicates:
            return ()
        statement = select(self.models.job.id).where(
            self.models.job.operation == OP_DELETE,
            self.models.job.state.in_((STATE_FENCING, STATE_DRAINING)),
            or_(*predicates),
        )
        if excluding_job_id is not None:
            statement = statement.where(self.models.job.id != excluding_job_id)
        return tuple(int(value) for value in self.db.execute(statement).scalars())

    def _lock_one(self, model: type, row_id: int, label: str) -> Any:
        row = self.db.execute(
            select(model)
            .where(model.id == row_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if row is None:
            if label == "job":
                raise WorkflowNotFound(f"Site-AI job {row_id} does not exist")
            raise WorkflowInvariantError(f"Site-AI {label} {row_id} does not exist")
        return row

    @staticmethod
    def _require_delete_row(
        row: Any,
        ticket: DeleteTicket,
        *,
        state: str | None = None,
    ) -> None:
        snapshot = job_snapshot(row)
        if (
            snapshot.job_id != ticket.job_id
            or snapshot.target_package_id != ticket.package_id
            or snapshot.operation != OP_DELETE
        ):
            raise WorkflowConflict("delete coordinator identity changed")
        if snapshot.state not in {STATE_FENCING, STATE_DRAINING}:
            raise WorkflowInvariantError("delete coordinator state is invalid")
        if state is not None and snapshot.state != state:
            raise WorkflowConflict(f"delete coordinator is not {state}")


class PackageDeleteCoordinator:
    """Orchestrate external cleanup/drain around the durable DB phases."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        drainer: PackageDrainer,
        snapshots: PackageSnapshotVerifier,
        assets: PackageDeleteAssets,
        models: WorkflowModels | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.drainer = drainer
        self.snapshots = snapshots
        self.assets = assets
        self.models = models or default_workflow_models()

    def request(
        self,
        package_id: int,
        replacements: Mapping[int, int] | None = None,
    ) -> DeleteFence:
        with self._transaction() as store:
            return store.fence(package_id, replacements)

    def delete(
        self,
        package_id: int,
        replacements: Mapping[int, int] | None = None,
    ) -> DeleteOutcome:
        ticket = self.request(package_id, replacements).ticket
        return self.advance(ticket)

    def advance(
        self,
        ticket: DeleteTicket,
    ) -> DeleteOutcome:
        """Resume ``fencing`` or ``draining`` from its durable state."""

        def read_intent(store: PackageDeleteStore) -> tuple[str, dict[int, int]]:
            job = store.get_delete(ticket)
            return (
                job.state,
                _decode_replacement_intent(
                    job.review_instruction,
                    ticket.package_id,
                ),
            )

        try:
            state, intent = self._read(read_intent)
        except WorkflowNotFound:
            if self._read(lambda store: store.deletion_committed(ticket)):
                self._cleanup_committed(ticket)
                return DeleteOutcome(ticket, (), already_committed=True)
            raise

        if state == STATE_FENCING:
            # This is safe for both a taken-over writer and a fresh delete job;
            # cleanup is required to be idempotent.
            self.assets.discard_superseded_workflow(
                ticket,
                verify_ticket=self._require_fencing_ticket,
            )
            self._require_no_conflicts(ticket)
            with self._transaction() as store:
                plan = store.plan_replacements(ticket)
        elif state == STATE_DRAINING:
            plan = self._read(lambda store: store.read_plan(ticket))
            _require_requested_plan_matches(
                plan,
                intent,
            )
        else:  # guarded by get_delete, retained for defensive type narrowing
            raise WorkflowInvariantError("delete coordinator state is invalid")

        with self.drainer.drain(plan.package_gate_ids):
            for package_id in plan.replacement_package_ids:
                self.snapshots.require_available(package_id)
            try:
                with self._transaction() as store:
                    outcome = store.finalize(
                        plan,
                        verified_replacement_package_ids=(plan.replacement_package_ids),
                    )
            except BaseException:
                committed = self._probe_final_outcome(ticket)
                if committed:
                    outcome = DeleteOutcome(
                        ticket,
                        plan.replacements,
                        already_committed=True,
                    )
                else:
                    raise

        self._cleanup_committed(ticket)
        return outcome

    def reconcile(self) -> DeleteReconcileReport:
        """Resume every durable delete job without one failure starving others."""

        tickets = self._read(lambda store: store.list_delete_tickets())
        outcomes: list[DeleteOutcome] = []
        failures: list[DeleteReconcileFailure] = []
        for ticket in tickets:
            try:
                outcomes.append(self.advance(ticket))
            except BaseException as error:
                failures.append(DeleteReconcileFailure(ticket, error))
        return DeleteReconcileReport(
            visited=tickets,
            outcomes=tuple(outcomes),
            failures=tuple(failures),
        )

    def _require_no_conflicts(self, ticket: DeleteTicket) -> None:
        conflicts = self._read(lambda store: store.conflicting_jobs(ticket))
        if conflicts:
            raise DeleteConflictsRemain([job.job_id for job in conflicts])

    def _probe_final_outcome(self, ticket: DeleteTicket) -> bool:
        try:
            return self._read(lambda store: store.deletion_committed(ticket))
        except BaseException as probe_error:
            raise DeleteOutcomeIndeterminate(
                "could not determine whether package deletion committed"
            ) from probe_error

    def _cleanup_committed(self, ticket: DeleteTicket) -> None:
        try:
            self.assets.discard_deleted_package(
                ticket,
                verify_ticket=self._require_committed_ticket,
            )
        except BaseException as exc:
            raise DeleteCleanupPending(ticket) from exc

    def _require_fencing_ticket(self, ticket: DeleteTicket) -> None:
        job = self._read(lambda store: store.get_delete(ticket))
        if job.state != STATE_FENCING:
            raise WorkflowConflict("delete coordinator is no longer fencing")

    def _require_committed_ticket(self, ticket: DeleteTicket) -> None:
        if not self._read(lambda store: store.deletion_committed(ticket)):
            raise WorkflowConflict("package deletion is not committed")

    def _read(self, operation: Callable[[PackageDeleteStore], Any]) -> Any:
        with self.session_factory() as db:
            return operation(PackageDeleteStore(db, models=self.models))

    @contextmanager
    def _transaction(self) -> Iterator[PackageDeleteStore]:
        with self.session_factory() as db:
            with db.begin():
                yield PackageDeleteStore(db, models=self.models)


def _require_requested_plan_matches(
    plan: DeletePlan,
    requested: Mapping[int, int],
) -> None:
    actual = plan.as_mapping()
    if set(requested) - set(actual) or any(
        package_id != requested.get(apex_id, 0)
        for apex_id, package_id in actual.items()
    ):
        raise WorkflowConflict(
            "durable drain intent differs from the requested replacements"
        )


def _optional_int(value: object) -> int | None:
    return None if value is None else int(value)


def _next_claim_epoch(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value < SIGNED_INT32_MAX
    ):
        raise WorkflowInvariantError("claim epoch is exhausted or invalid")
    return value + 1


__all__ = [
    "ApexReplacement",
    "DeleteCleanupPending",
    "DeleteConflictsRemain",
    "DeleteDrainUnavailable",
    "DeleteFence",
    "DeleteOutcome",
    "DeleteOutcomeIndeterminate",
    "DeletePlan",
    "DeleteReconcileFailure",
    "DeleteReconcileReport",
    "DeleteTicket",
    "DeleteTicketVerifier",
    "GatePackageDrainer",
    "PackageDeleteAssets",
    "PackageDeleteCoordinator",
    "PackageDeleteError",
    "PackageDeleteStore",
    "PackageDrainer",
    "PackageSnapshotVerifier",
    "ReleaseSnapshotVerifier",
    "StoredPackageDeleteAssets",
]
