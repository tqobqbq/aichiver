"""Crash-recoverable orchestration of the package-delete saga."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator, Mapping

from sqlalchemy.orm import Session

from aichiver.site_ai.workflow.delete.models import (
    DeleteCleanupPending,
    DeleteConflictsRemain,
    DeleteFence,
    DeleteOutcome,
    DeleteOutcomeIndeterminate,
    DeleteReconcileFailure,
    DeleteReconcileReport,
    DeleteTicket,
    PackageDeleteAssets,
    ReplacementRevisionVerifier,
    decode_replacement_intent,
    require_requested_plan_matches,
)
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.workflow.state import (
    STATE_DRAINING,
    STATE_FENCING,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
)
from aichiver.site_ai.workflow.store.models import (
    WorkflowModels,
    default_workflow_models,
)


class PackageDeleteCoordinator:
    """Orchestrate external cleanup and drain around durable DB phases."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        revisions: ReplacementRevisionVerifier,
        assets: PackageDeleteAssets,
        models: WorkflowModels | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.revisions = revisions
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

    def advance(self, ticket: DeleteTicket) -> DeleteOutcome:
        """Resume ``fencing`` or ``draining`` from its durable state."""

        def read_intent(store: PackageDeleteStore) -> tuple[str, dict[int, int]]:
            job = store.get_delete(ticket)
            return (
                job.state,
                decode_replacement_intent(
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
            self.assets.discard_superseded_workflow(
                ticket,
                verify_ticket=self._require_fencing_ticket,
            )
            self._require_no_conflicts(ticket)
            with self._transaction() as store:
                plan = store.plan_replacements(ticket)
        elif state == STATE_DRAINING:
            plan = self._read(lambda store: store.read_plan(ticket))
            require_requested_plan_matches(plan, intent)
        else:
            raise WorkflowInvariantError("delete coordinator state is invalid")

        for package_id in plan.replacement_package_ids:
            self.revisions.require_available(package_id)
        try:
            with self._transaction() as store:
                outcome = store.finalize(
                    plan,
                    verified_replacement_package_ids=plan.replacement_package_ids,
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


__all__ = ["PackageDeleteCoordinator"]
