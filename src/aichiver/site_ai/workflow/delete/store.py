"""Transaction-bound persistence for the package-delete saga."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.site_ai.workflow.delete.models import (
    ApexReplacement,
    DeleteConflictsRemain,
    DeleteFence,
    DeleteOutcome,
    DeleteOutcomeIndeterminate,
    DeletePlan,
    DeleteTicket,
    decode_replacement_intent as _decode_replacement_intent,
    encode_replacement_intent as _encode_replacement_intent,
    require_requested_plan_matches,
)
from aichiver.site_ai.workflow.state import (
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
from aichiver.site_ai.workflow.store.models import (
    WorkflowModels,
    default_workflow_models,
)
from aichiver.site_ai.workflow.store.store import (
    require_package_not_reserved_for_delete,
)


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
        if [int(row.id) for row in jobs] != [int(row.id) for row in preliminary_jobs]:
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
                if requested_intent is not None and requested != stored_intent:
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
                old_commit_oid = row.candidate_commit_oid
                candidate_condition = (
                    self.models.job.candidate_commit_oid.is_(None)
                    if old_commit_oid is None
                    else self.models.job.candidate_commit_oid == old_commit_oid
                )
                result = self.db.execute(
                    update(self.models.job)
                    .where(
                        self.models.job.id == int(row.id),
                        self.models.job.target_package_id == package_id,
                        self.models.job.operation == old_operation,
                        self.models.job.state == old_state,
                        self.models.job.claim_epoch == old_epoch,
                        candidate_condition,
                    )
                    .values(
                        operation=OP_DELETE,
                        state=STATE_FENCING,
                        review_instruction=initial_intent,
                        candidate_commit_oid=None,
                        activation_expected_current_package_id=None,
                        activation_expected_current_commit_oid=None,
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
                candidate_commit_oid=None,
                activation_expected_current_package_id=None,
                activation_expected_current_commit_oid=None,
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
            ).scalars()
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
            require_requested_plan_matches(plan, requested)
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
        desired = {apex_id: requested.get(apex_id, 0) for apex_id in current_ids}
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
            raise WorkflowConflict("replacement intent changed during delete planning")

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
                self.models.job.candidate_commit_oid.is_(None),
            )
            .values(
                state=STATE_DRAINING,
                apex_domain_id=None,
                candidate_commit_oid=None,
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
                "the complete replacement revision set was not verified"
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
        require_requested_plan_matches(plan, durable_intent)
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
            predicates.append(self.models.job.target_package_id.in_(related_packages))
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


__all__ = ["PackageDeleteStore"]
