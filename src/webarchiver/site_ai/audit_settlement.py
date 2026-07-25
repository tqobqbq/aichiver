from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import event
from sqlalchemy.orm import Session

from webarchiver.site_ai.gitops import snapshot_review_package
from webarchiver.site_ai.review_assets import append_review_event_rows


MAX_PENDING_REVIEW_EVENTS = 256
MAX_PENDING_REVIEW_BYTES = 1024 * 1024

_LOGGER = logging.getLogger(__name__)
_PENDING_KEY = "webarchiver_pending_review_audit"


class ReviewAuditBudgetExceeded(ValueError):
    """A transaction attempted to buffer an unsafe amount of review audit."""


@dataclass(frozen=True, slots=True)
class ReviewGitSnapshot:
    apex_hostname: str
    package_id: int
    message: str


@dataclass(frozen=True, slots=True)
class _PendingReviewEvent:
    package_path: str
    row: str
    git_snapshot: ReviewGitSnapshot | None


@dataclass(slots=True)
class _PendingReviewAudit:
    events: list[_PendingReviewEvent] = field(default_factory=list)
    size_bytes: int = 0


def schedule_review_event(
    db: Session,
    package_path: str,
    *,
    event_name: str,
    payload: Mapping[str, object],
    git_snapshot: ReviewGitSnapshot | None = None,
) -> None:
    """Buffer one immutable event until a confirmed root transaction commit."""

    if not db.in_transaction():
        raise RuntimeError("review audit requires an active database transaction")
    normalized_event = str(event_name or "").strip()
    normalized_path = str(package_path or "")
    if not normalized_event:
        raise ValueError("review audit event name is required")
    if not normalized_path:
        raise ValueError("review audit package path is required")

    row = json.dumps(
        {
            **dict(payload),
            "event": normalized_event,
            "recorded_at": datetime.now(UTC).isoformat(),
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ) + "\n"
    size_bytes = len(row.encode("utf-8")) + len(normalized_path.encode("utf-8"))
    if git_snapshot is not None:
        size_bytes += len(git_snapshot.apex_hostname.encode("utf-8"))
        size_bytes += len(git_snapshot.message.encode("utf-8")) + 8

    pending = db.info.get(_PENDING_KEY)
    if pending is None:
        pending = _PendingReviewAudit()
        db.info[_PENDING_KEY] = pending
    elif not isinstance(pending, _PendingReviewAudit):
        raise RuntimeError("review audit transaction state is invalid")
    if len(pending.events) >= MAX_PENDING_REVIEW_EVENTS:
        raise ReviewAuditBudgetExceeded(
            f"review audit exceeds {MAX_PENDING_REVIEW_EVENTS} events per transaction"
        )
    if pending.size_bytes + size_bytes > MAX_PENDING_REVIEW_BYTES:
        raise ReviewAuditBudgetExceeded(
            f"review audit exceeds {MAX_PENDING_REVIEW_BYTES} bytes per transaction"
        )
    pending.events.append(
        _PendingReviewEvent(
            package_path=normalized_path,
            row=row,
            git_snapshot=git_snapshot,
        )
    )
    pending.size_bytes += size_bytes


def _publish(pending: _PendingReviewAudit) -> None:
    rows_by_path: dict[str, list[str]] = {}
    snapshots_by_path: dict[str, ReviewGitSnapshot] = {}
    for item in pending.events:
        rows_by_path.setdefault(item.package_path, []).append(item.row)
        if item.git_snapshot is not None:
            snapshots_by_path[item.package_path] = item.git_snapshot

    published_paths: set[str] = set()
    for package_path, rows in rows_by_path.items():
        try:
            append_review_event_rows(package_path, rows)
        except Exception:
            _LOGGER.exception(
                "review audit publication failed after database commit: package_path=%s events=%d",
                package_path,
                len(rows),
            )
        else:
            published_paths.add(package_path)

    for package_path, snapshot in snapshots_by_path.items():
        if package_path not in published_paths:
            continue
        try:
            result = snapshot_review_package(
                package_path=package_path,
                apex_hostname=snapshot.apex_hostname,
                package_id=snapshot.package_id,
                message=snapshot.message,
            )
        except Exception:
            _LOGGER.exception(
                "review Git snapshot failed after database commit: package_id=%s",
                snapshot.package_id,
            )
            continue
        if (
            not result.get("managed")
            or not result.get("committed")
            or not result.get("commit")
            or result.get("error")
        ):
            _LOGGER.error(
                "review Git snapshot unavailable after database commit: package_id=%s reason=%s",
                snapshot.package_id,
                result.get("reason") or result.get("error") or "unknown",
            )


@event.listens_for(Session, "after_commit")
def _publish_after_root_commit(db: Session) -> None:
    if db.in_nested_transaction():
        return
    pending = db.info.pop(_PENDING_KEY, None)
    if not isinstance(pending, _PendingReviewAudit) or not pending.events:
        return
    try:
        _publish(pending)
    except Exception:
        # A publisher bug must never make a completed database commit look
        # unsuccessful to its caller, nor leave the batch eligible for replay.
        _LOGGER.exception("unexpected review audit settlement failure after database commit")


@event.listens_for(Session, "after_rollback")
def _discard_after_rollback(db: Session) -> None:
    # Conservatively discard the whole root batch after any SAVEPOINT rollback.
    # Losing an earlier audit item is preferable to publishing a rolled-back one.
    db.info.pop(_PENDING_KEY, None)


@event.listens_for(Session, "after_transaction_end")
def _discard_unsettled_root(_db: Session, transaction: object) -> None:
    if getattr(transaction, "parent", None) is None:
        _db.info.pop(_PENDING_KEY, None)


__all__ = [
    "MAX_PENDING_REVIEW_BYTES",
    "MAX_PENDING_REVIEW_EVENTS",
    "ReviewAuditBudgetExceeded",
    "ReviewGitSnapshot",
    "schedule_review_event",
]
