"""Transaction-bound persistence facade for the Site-AI workflow.

Methods flush but never commit or roll back. Callers compose each short state
transition with their transaction and external saga steps.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from aichiver.site_ai.workflow.delete.models import decode_replacement_intent
from aichiver.site_ai.workflow.state import (
    ClaimToken,
    OP_DELETE,
    OP_SELECT,
    STATE_DRAINING,
    STATE_FENCING,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
    job_snapshot,
    require_package_id,
)

from .claims import _ClaimOperations, _job_id
from .models import WorkflowModels, default_workflow_models
from .observations import _ObservationOperations
from .transitions import _TransitionOperations


def require_package_not_reserved_for_delete(
    db: Session,
    models: WorkflowModels,
    package_id: int,
    *,
    excluding_job_id: int | None = None,
) -> None:
    """Reject a writer while a delete owns this replacement.

    The caller must first lock the package row. Delete planning takes the same
    lock before publishing either a fencing intent or pending bindings.
    """

    package_id = require_package_id(package_id, allow_default=True)
    # Validate every durable delete coordinator before applying state filters.
    delete_rows = (
        db.execute(
            select(models.job)
            .where(
                or_(
                    models.job.operation == OP_DELETE,
                    models.job.state.in_((STATE_FENCING, STATE_DRAINING)),
                )
            )
            .order_by(models.job.id)
            .execution_options(populate_existing=True)
        )
        .scalars()
        .all()
    )
    for row in delete_rows:
        snapshot = job_snapshot(row)
        assert snapshot.target_package_id is not None
        decode_replacement_intent(
            snapshot.review_instruction,
            snapshot.target_package_id,
        )
    if package_id == 0:
        return
    job = models.job
    apex = models.apex
    reservation = (
        select(job.id)
        .join(
            apex,
            and_(
                apex.site_ai_package_id == job.target_package_id,
                apex.site_ai_package_waiting.is_(True),
            ),
        )
        .where(
            job.operation == OP_DELETE,
            job.state == STATE_DRAINING,
            apex.pending_site_ai_package_id == package_id,
        )
        .limit(1)
    )
    if excluding_job_id is not None:
        reservation = reservation.where(job.id != excluding_job_id)
    if db.execute(reservation).scalar_one_or_none() is not None:
        raise WorkflowConflict("package is reserved as a draining delete replacement")

    fencing_statement = select(
        job.target_package_id,
        job.review_instruction,
    ).where(
        job.operation == OP_DELETE,
        job.state == STATE_FENCING,
    )
    if excluding_job_id is not None:
        fencing_statement = fencing_statement.where(job.id != excluding_job_id)
    fencing = db.execute(fencing_statement).all()
    for target_package_id, encoded in fencing:
        if target_package_id is None:
            raise WorkflowInvariantError("delete coordinator has no target package")
        replacements = decode_replacement_intent(
            encoded,
            require_package_id(int(target_package_id)),
        )
        if package_id in replacements.values():
            raise WorkflowConflict(
                "package is reserved as a fencing delete replacement"
            )


class WorkflowStore(
    _ClaimOperations,
    _TransitionOperations,
    _ObservationOperations,
):
    """The only supported writer of apex/package/job coordination state."""

    def __init__(
        self,
        db: Session,
        *,
        models: WorkflowModels | None = None,
    ) -> None:
        self.db = db
        self.models = models or default_workflow_models()

    def _lock_apex(self, apex_domain_id: int) -> Any:
        return self._lock_one(
            self.models.apex,
            apex_domain_id,
            label="apex",
        )

    def _lock_package(self, package_id: int) -> Any:
        return self._lock_one(
            self.models.package,
            package_id,
            label="package",
        )

    def _lock_job(self, job_id: int) -> Any:
        return self._lock_one(self.models.job, _job_id(job_id), label="job")

    def _lock_one(self, model: type, row_id: int, *, label: str) -> Any:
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

    def _require_apex_available(self, apex: Any) -> None:
        if bool(apex.site_ai_package_waiting):
            raise WorkflowConflict("apex already has an unfinished workflow")
        if apex.pending_site_ai_package_id is not None:
            raise WorkflowInvariantError("idle apex unexpectedly has a pending package")

    def _require_pending_open(self, apex: Any) -> None:
        if not bool(apex.site_ai_package_waiting):
            raise WorkflowConflict("apex is no longer waiting")
        if apex.pending_site_ai_package_id is not None:
            raise WorkflowConflict("apex target is already selected")

    def _require_pending_target(self, apex: Any, package_id: int) -> None:
        if not bool(apex.site_ai_package_waiting):
            raise WorkflowConflict("apex is no longer waiting")
        if apex.pending_site_ai_package_id != package_id:
            raise WorkflowConflict("apex pending target changed")

    def _require_unselected(self, row: Any) -> None:
        if row.operation != OP_SELECT or row.target_package_id is not None:
            raise WorkflowConflict("job target is already frozen")

    def _require_claimed_row(
        self,
        row: Any,
        token: ClaimToken,
        *,
        state: str,
    ) -> None:
        if (
            int(row.id) != token.job_id
            or row.claim_owner != token.owner
            or int(row.claim_epoch) != token.epoch
            or row.state != state
        ):
            raise WorkflowConflict("job claim or state is stale")

    def _require_no_apex_job(self, apex_domain_id: int) -> None:
        ids = (
            self.db.execute(
                select(self.models.job.id)
                .where(self.models.job.apex_domain_id == apex_domain_id)
                .limit(2)
            )
            .scalars()
            .all()
        )
        if ids:
            raise WorkflowConflict("apex already has an unfinished job")

    def _require_no_package_writer(
        self,
        package_id: int,
        *,
        excluding_job_id: int | None = None,
    ) -> None:
        statement = select(self.models.job.id).where(
            self.models.job.target_package_id == package_id
        )
        if excluding_job_id is not None:
            statement = statement.where(self.models.job.id != excluding_job_id)
        if self.db.execute(statement.limit(1)).scalar_one_or_none() is not None:
            raise WorkflowConflict("package already has an unfinished writer")

    def _require_not_delete_fenced(
        self,
        package_id: int,
        *,
        excluding_job_id: int | None = None,
    ) -> None:
        statement = select(self.models.job).where(
            self.models.job.target_package_id == package_id,
            or_(
                self.models.job.operation == OP_DELETE,
                self.models.job.state.in_((STATE_FENCING, STATE_DRAINING)),
            ),
        )
        if excluding_job_id is not None:
            statement = statement.where(self.models.job.id != excluding_job_id)
        rows = (
            self.db.execute(
                statement.order_by(self.models.job.id).execution_options(
                    populate_existing=True
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            snapshot = job_snapshot(row)
            if snapshot.operation != OP_DELETE:
                raise WorkflowInvariantError("delete fence vocabulary is invalid")
        if rows:
            raise WorkflowConflict("package is fenced for deletion")

    def _require_not_delete_replacement(self, package_id: int) -> None:
        require_package_not_reserved_for_delete(
            self.db,
            self.models,
            package_id,
        )


__all__ = ["WorkflowStore"]
