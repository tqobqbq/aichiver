"""Commit notifications inside the single application leader; SQL remains authoritative."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from threading import RLock
from weakref import WeakKeyDictionary

from sqlalchemy import event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from aichiver.db.enums import LlmState
from aichiver.db.models import (
    ApexDomain, AuthoringWorkflow, LlmExecutionPolicy, LlmJob, RuntimeFailureEvent, SiteAiPackage,
)


@dataclass
class AuthoringChanges:
    workflows: set[int] = field(default_factory=set)
    cancelled_failures: set[int] = field(default_factory=set)
    jobs: set[int] = field(default_factory=set)
    apexes: set[int] = field(default_factory=set)
    packages: set[int] = field(default_factory=set)
    policy: bool = False
    failures: bool = False

    def __bool__(self) -> bool:
        return bool(self.workflows or self.jobs or self.apexes or self.packages or self.policy or self.failures)

    def merge(self, other: AuthoringChanges) -> None:
        for name in ("workflows", "cancelled_failures", "jobs", "apexes", "packages"):
            getattr(self, name).update(getattr(other, name))
        self.policy |= other.policy
        self.failures |= other.failures


_listeners: WeakKeyDictionary[Engine, set[Callable[[AuthoringChanges], None]]] = WeakKeyDictionary()
_lock = RLock()
_KEY = "aichiver.authoring_changes"


def subscribe(engine: Engine, callback: Callable[[AuthoringChanges], None]) -> Callable[[], None]:
    with _lock:
        _listeners.setdefault(engine, set()).add(callback)

    def unsubscribe() -> None:
        with _lock:
            callbacks = _listeners.get(engine)
            if callbacks is not None:
                callbacks.discard(callback)
                if not callbacks:
                    del _listeners[engine]

    return unsubscribe


@event.listens_for(Session, "after_flush")
def _collect(db: Session, _context: object) -> None:
    engine = db.get_bind().engine
    with _lock:
        if engine not in _listeners:
            return
    transaction = db.get_nested_transaction() or db.get_transaction()
    changes = db.info.setdefault(_KEY, {}).setdefault(transaction, AuthoringChanges())
    for row in db.new | db.dirty | db.deleted:
        if isinstance(row, AuthoringWorkflow):
            changes.workflows.add(row.id)
            if row.state == LlmState.CANCELLED and LlmState.FAILED in inspect(row).attrs.state.history.deleted:
                changes.cancelled_failures.add(row.id)
        elif isinstance(row, LlmJob):
            changes.jobs.add(row.id)
            changes.workflows.add(row.workflow_id)
        elif isinstance(row, ApexDomain) and any(
            inspect(row).attrs[name].history.has_changes() for name in ("status", "site_ai_package_id")
        ):
            changes.apexes.add(row.id)
        elif isinstance(row, SiteAiPackage):
            changes.packages.add(row.id)
        elif isinstance(row, LlmExecutionPolicy):
            changes.policy = True
        elif isinstance(row, RuntimeFailureEvent):
            changes.failures = True


@event.listens_for(Session, "after_commit")
def _publish(db: Session) -> None:
    transaction = db.get_nested_transaction() or db.get_transaction()
    pending = db.info.get(_KEY, {})
    changes = pending.pop(transaction, None)
    if not changes:
        return
    if transaction.parent is not None:
        pending.setdefault(transaction.parent, AuthoringChanges()).merge(changes)
        return
    db.info.pop(_KEY, None)
    with _lock:
        callbacks = tuple(_listeners.get(db.get_bind().engine, ()))
    for callback in callbacks:
        callback(changes)


@event.listens_for(Session, "after_soft_rollback")
def _rollback(db: Session, transaction: object) -> None:
    if transaction.parent is None:
        db.info.pop(_KEY, None)
    else:
        db.info.get(_KEY, {}).pop(transaction, None)
