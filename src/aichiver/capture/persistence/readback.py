"""Readback and reconciliation of durable capture writes."""

from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.capture_identity import CAPTURE_GENERATOR_SLOT

from .graph import _assert_requested_url, _capture_fingerprints
from .models import (
    _CAPTURE_MODELS,
    CaptureIdentityMismatchError,
    CaptureInsertResult,
    CaptureReconciliationStatus,
    CaptureWriteIntent,
    _capture_id_or_none,
    _capture_kind,
    _identifier,
    _required_identifier,
)


def capture_write_is_persisted(
    db: Session,
    *,
    result: CaptureInsertResult,
    intent: CaptureWriteIntent,
    expected_url: str | None = None,
    lock_for_settlement: bool = False,
) -> bool:
    """Prove the exact graph intended by one allocation result.

    The same proof is suitable for later reconciliation on a fresh connection.
    A match proves that this candidate graph exists and therefore prevents a
    duplicate retry; it does not turn an indeterminate outer COMMIT into an
    ordinary successful workflow outcome.
    """

    return (
        _reconcile_capture_write(
            db,
            result=result,
            intent=intent,
            expected_url=expected_url,
            lock_for_settlement=lock_for_settlement,
        )
        is CaptureReconciliationStatus.MATCHING
    )

def _reconcile_capture_write(
    db: Session,
    *,
    result: CaptureInsertResult,
    intent: CaptureWriteIntent,
    expected_url: str | None,
    lock_for_settlement: bool,
) -> CaptureReconciliationStatus:
    if not isinstance(result, CaptureInsertResult):
        raise TypeError("result must be CaptureInsertResult")
    if not isinstance(intent, CaptureWriteIntent):
        raise TypeError("intent must be CaptureWriteIntent")
    if not isinstance(lock_for_settlement, bool):
        raise TypeError("lock_for_settlement must be a bool")

    parts = result.parts
    if (
        parts.finished_project_second != result.expected_finished_project_second
        or parts.generator_slot != CAPTURE_GENERATOR_SLOT
        or parts.duration_tick < result.initial_duration_tick
    ):
        return CaptureReconciliationStatus.CONFLICTING

    db.flush()
    model = _CAPTURE_MODELS[intent.capture_kind]
    query = db.query(model).filter(model.id == result.capture_id).populate_existing()
    if lock_for_settlement:
        query = query.with_for_update()
    capture = query.one_or_none()
    if capture is None:
        return CaptureReconciliationStatus.MISSING
    if not _capture_matches_intent(capture, intent):
        return CaptureReconciliationStatus.CONFLICTING

    try:
        complete = capture_is_persisted(
            db,
            capture_kind=intent.capture_kind,
            capture_id=result.capture_id,
            expected_url_id=intent.url_id,
            expected_url=expected_url,
            lock_for_settlement=lock_for_settlement,
        )
    except CaptureIdentityMismatchError:
        return CaptureReconciliationStatus.CONFLICTING
    return (
        CaptureReconciliationStatus.MATCHING
        if complete
        else CaptureReconciliationStatus.INCOMPLETE
    )

def _capture_matches_intent(capture: object, intent: CaptureWriteIntent) -> bool:
    response_field = (
        "response_artifact_id" if intent.capture_kind == "post" else "artifact_id"
    )
    return (
        getattr(capture, "url_id", None) == intent.url_id
        and getattr(capture, response_field, None) == intent.response_artifact_id
        and getattr(capture, "content_type_code", None) == intent.content_type_code
        and getattr(capture, "proxy_endpoint_id", None) == intent.proxy_endpoint_id
        and getattr(capture, "http_status", None) == intent.http_status
        and getattr(capture, "final_url_override", None) == intent.final_url_override
        and (
            intent.capture_kind == "get"
            or getattr(capture, "request_artifact_id", None)
            == intent.request_artifact_id
        )
    )

def capture_is_persisted(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
    expected_url_id: int | None = None,
    expected_url: str | None = None,
    lock_for_settlement: bool = False,
) -> bool:
    """Verify one complete capture graph and, optionally, its requested URL."""

    kind = _capture_kind(capture_kind)
    normalized_id = _capture_id_or_none(capture_id)
    if normalized_id is None:
        return False
    db.flush()
    key = (kind, normalized_id)
    if key not in _capture_fingerprints(
        db,
        (key,),
        lock_for_settlement=lock_for_settlement,
    ):
        return False

    model = _CAPTURE_MODELS[kind]
    capture = (
        db.query(model)
        .filter(model.id == normalized_id)
        .populate_existing()
        .one_or_none()
    )
    if capture is None:
        return False
    url_id = _identifier(getattr(capture, "url_id", None))
    normalized_expected_url_id = (
        _required_identifier(expected_url_id, "expected_url_id")
        if expected_url_id is not None
        else None
    )
    if normalized_expected_url_id is not None and url_id != normalized_expected_url_id:
        raise CaptureIdentityMismatchError(
            f"{kind} capture {normalized_id} belongs to URL id {url_id}, "
            f"not {normalized_expected_url_id}"
        )
    if expected_url is not None:
        _assert_requested_url(
            db,
            capture_kind=kind,
            capture_id=normalized_id,
            url_id=url_id,
            expected_url=expected_url,
        )
    return True
