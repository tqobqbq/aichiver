from __future__ import annotations

from dataclasses import dataclass
import logging

from sqlalchemy import event
from sqlalchemy.orm import Session

from webarchiver.db.models import SiteAiPackage
from webarchiver.site_ai.gitops import (
    PreparedPackageCommit,
    discard_prepared_package_commit,
    publish_prepared_package_commit,
)


_LOGGER = logging.getLogger(__name__)
_PENDING_KEY = "webarchiver_pending_package_git_approvals"
_MAX_PENDING_TRANSACTIONS = 4
_MAX_APPROVALS_PER_TRANSACTION = 16


@dataclass(slots=True)
class _PendingApproval:
    prepared: PreparedPackageCommit
    outcome: str | None = None


@dataclass(slots=True)
class _ApprovalBatch:
    transaction: object
    approvals: list[_PendingApproval]


def schedule_approval_git_publication(
    db: Session,
    prepared: PreparedPackageCommit,
) -> None:
    """Bind a retained Git commit to the current root database transaction."""

    transaction = db.get_transaction()
    if transaction is None:
        raise RuntimeError("package Git approval requires an active root transaction")
    registry = db.info.setdefault(_PENDING_KEY, {})
    if not isinstance(registry, dict):
        raise RuntimeError("package Git approval settlement registry is invalid")
    key = id(transaction)
    batch = registry.get(key)
    if batch is None:
        if len(registry) >= _MAX_PENDING_TRANSACTIONS:
            raise RuntimeError("package Git approval settlement registry is full")
        batch = _ApprovalBatch(transaction, [])
        registry[key] = batch
    if not isinstance(batch, _ApprovalBatch) or batch.transaction is not transaction:
        raise RuntimeError("package Git approval transaction identity collided")
    if len(batch.approvals) >= _MAX_APPROVALS_PER_TRANSACTION:
        raise RuntimeError("too many package Git approvals in one transaction")
    batch.approvals.append(_PendingApproval(prepared))


def _current_batch(db: Session) -> _ApprovalBatch | None:
    transaction = db.get_transaction()
    registry = db.info.get(_PENDING_KEY)
    if transaction is None or not isinstance(registry, dict):
        return None
    batch = registry.get(id(transaction))
    return (
        batch
        if isinstance(batch, _ApprovalBatch) and batch.transaction is transaction
        else None
    )


@event.listens_for(Session, "after_commit")
def _mark_committed(db: Session) -> None:
    if db.in_nested_transaction():
        return
    batch = _current_batch(db)
    if batch is not None:
        for approval in batch.approvals:
            if approval.outcome != "cancelled":
                approval.outcome = "committed"


@event.listens_for(Session, "after_rollback")
def _mark_rolled_back(db: Session) -> None:
    batch = _current_batch(db)
    if batch is not None:
        for approval in batch.approvals:
            approval.outcome = (
                "cancelled" if db.in_nested_transaction() else "rolled_back"
            )


@event.listens_for(Session, "after_transaction_end")
def _settle_after_root_transaction(db: Session, transaction: object) -> None:
    if getattr(transaction, "parent", None) is not None:
        return
    registry = db.info.get(_PENDING_KEY)
    if not isinstance(registry, dict):
        return
    batch = registry.get(id(transaction))
    if not isinstance(batch, _ApprovalBatch) or batch.transaction is not transaction:
        return
    registry.pop(id(transaction), None)
    if not registry:
        db.info.pop(_PENDING_KEY, None)
    for approval in batch.approvals:
        try:
            _settle(db, approval)
        except BaseException:
            # A completed database transaction must not be reported as failed.
            # The prepared ref remains an exact, recoverable orphan on any
            # publish/discard error because every ref mutation is CAS guarded.
            _LOGGER.exception(
                "package Git approval settlement failed; prepared ref retained when possible: "
                "package_id=%s commit=%s ref=%s",
                approval.prepared.package_id,
                approval.prepared.commit,
                approval.prepared.prepared_ref,
            )


def _settle(db: Session, approval: _PendingApproval) -> None:
    outcome = approval.outcome
    if outcome is None:
        outcome = _reconcile_database_commit(db, approval.prepared)
    if outcome == "committed":
        publish_prepared_package_commit(approval.prepared)
        return
    if outcome == "rolled_back":
        discard_prepared_package_commit(approval.prepared)
        return
    if outcome == "cancelled":
        _LOGGER.critical(
            "nested rollback made package Git approval membership ambiguous; "
            "prepared ref retained without publication: package_id=%s commit=%s ref=%s",
            approval.prepared.package_id,
            approval.prepared.commit,
            approval.prepared.prepared_ref,
        )
        return
    _LOGGER.critical(
        "package Git approval database outcome is unknown; prepared ref retained: "
        "package_id=%s commit=%s ref=%s",
        approval.prepared.package_id,
        approval.prepared.commit,
        approval.prepared.prepared_ref,
    )


def _reconcile_database_commit(
    db: Session,
    prepared: PreparedPackageCommit,
) -> str | None:
    try:
        bind = db.get_bind()
        independent_bind = getattr(bind, "engine", bind)
        with Session(
            bind=independent_bind,
            autoflush=False,
            expire_on_commit=False,
        ) as verification:
            row = verification.get(SiteAiPackage, prepared.package_id)
            if (
                row is not None
                and row.approved_git_commit == prepared.commit
                and row.package_path == prepared.package_path
            ):
                return "committed"
    except Exception:
        _LOGGER.exception(
            "could not reconcile package Git approval database outcome: package_id=%s",
            prepared.package_id,
        )
    return None


__all__ = ["schedule_approval_git_publication"]
