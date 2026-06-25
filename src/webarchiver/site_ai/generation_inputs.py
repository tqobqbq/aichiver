from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, FrontierAttempt, FullDomain, GetCapture, PostCapture, SiteAiPackage, Url
from webarchiver.scheduler.domain_identity import extract_apex_domain


TRIAL_OR_BLOCKED_STATUSES = {"trial_captured", "trial_failed", "blocked_trial_quota"}


def is_trial_or_blocked_result(result: dict[str, object]) -> bool:
    return str(result.get("status") or "").strip() in TRIAL_OR_BLOCKED_STATUSES


def apex_id_from_capture_result(db: Session, result: dict[str, object], *, url: str | None) -> int | None:
    capture_id = int_or_none(result.get("capture_id"))
    capture_kind = str(result.get("capture_kind") or "").strip().lower()
    if capture_id is not None and capture_kind:
        apex_id = apex_id_for_capture(db, capture_kind=capture_kind, capture_id=capture_id)
        if apex_id is not None:
            return apex_id

    attempt_id = int_or_none(result.get("frontier_attempt_id"))
    if attempt_id is not None:
        attempt = db.query(FrontierAttempt).filter(FrontierAttempt.id == attempt_id).one_or_none()
        if attempt is not None:
            return apex_id_for_url_id(db, attempt.url_id)

    audit = result.get("frontier_decision_audit")
    if isinstance(audit, dict):
        selected_url_id = int_or_none(audit.get("selected_url_id"))
        if selected_url_id is not None:
            apex_id = apex_id_for_url_id(db, selected_url_id)
            if apex_id is not None:
                return apex_id

    if isinstance(url, str) and url.strip():
        apex_hostname = extract_apex_domain(url)
        row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one_or_none()
        return row.id if row is not None else None
    return None


def apex_id_for_capture(db: Session, *, capture_kind: str, capture_id: int) -> int | None:
    if capture_kind == "get":
        row = db.query(GetCapture.url_id).filter(GetCapture.id == capture_id).one_or_none()
    elif capture_kind == "post":
        row = db.query(PostCapture.url_id).filter(PostCapture.id == capture_id).one_or_none()
    else:
        return None
    return apex_id_for_url_id(db, row[0]) if row is not None else None


def apex_id_for_url_id(db: Session, url_id: int | None) -> int | None:
    if url_id is None:
        return None
    row = (
        db.query(FullDomain.apex_domain_id)
        .join(Url, Url.full_domain_id == FullDomain.id)
        .filter(Url.id == url_id)
        .one_or_none()
    )
    return int(row[0]) if row is not None else None


def pending_site_ai_package(db: Session, *, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status.in_(("staging", "candidate", "frozen")),
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def apex_for_generation_request(
    db: Session,
    *,
    apex_domain_id: int | None,
    apex_hostname: str | None,
) -> ApexDomain:
    query = db.query(ApexDomain).filter(ApexDomain.is_deleted.is_(False))
    if apex_domain_id is not None:
        row = query.filter(ApexDomain.id == apex_domain_id).one_or_none()
    elif apex_hostname is not None and apex_hostname.strip():
        row = query.filter(ApexDomain.apex_hostname == apex_hostname.strip().lower().strip(".")).one_or_none()
    else:
        raise ValueError("apex_domain_id or apex_hostname is required")
    if row is None:
        raise LookupError("apex domain not found")
    return row


def int_or_none(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None
