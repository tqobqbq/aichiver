"""Domain queries and read-side use cases used by transport adapters."""

from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.authoring.policy import AuthoringPolicy, AuthoringPolicyRepository
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.list_search import SearchMode, domain_search
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, FullDomain, SiteAiPackage
from aichiver.packages.routing import APEX_PENDING_PACKAGE, APEX_STATE, APEX_WAITING, PACKAGE_WRITER

def list_domains(
    db: Session,
    *,
    query_text: str,
    before: int | None,
    limit: int,
    offset: int = 0,
    match: SearchMode = "exact",
) -> tuple[list[dict[str, object]], bool]:
    query = (
        db.query(ApexDomain, APEX_STATE, APEX_PENDING_PACKAGE, APEX_WAITING, PACKAGE_WRITER,
                 ApexBlacklistEntry.apex_domain_id.is_not(None))
        .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
        .outerjoin(ApexBlacklistEntry, ApexBlacklistEntry.apex_domain_id == ApexDomain.id)
    )
    if query_text:
        query = query.filter(domain_search(ApexDomain, query_text, match))
    if before is not None:
        query = query.filter(ApexDomain.id < before)
    query = query.order_by(ApexDomain.id.desc())
    if offset:
        query = query.offset(offset)
    rows = query.limit(limit + 1).all()
    if not rows:
        return [], False
    policy = AuthoringPolicyRepository().read(db)
    return [
        _domain_item(row, policy, state, pending_package, waiting, writer, blacklisted)
        for row, state, pending_package, waiting, writer, blacklisted in rows[:limit]
    ], len(rows) > limit


def list_full_domains(
    db: Session, *, query_text: str, match: SearchMode,
    before: int | None, offset: int, limit: int,
) -> tuple[list[dict[str, object]], bool]:
    query = db.query(FullDomain, ApexDomain).join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
    if query_text:
        query = query.filter(domain_search(FullDomain, query_text, match))
    if before is not None:
        query = query.filter(FullDomain.id < before)
    rows = query.order_by(FullDomain.id.desc()).offset(offset).limit(limit + 1).all()
    items = [{
        "id": domain.id,
        "hostname": ".".join(filter(None, (domain.subdomain, apex.apex_hostname))),
        "subdomain": domain.subdomain,
        "apex_domain_id": apex.id,
        "apex_hostname": apex.apex_hostname,
        "site_ai_package_id": apex.site_ai_package_id,
        "status": apex.status.value,
    } for domain, apex in rows[:limit]]
    return items, len(rows) > limit


def update_domain_status(
    db: Session,
    apex_domain_id: int,
    status: ApexDomainStatus,
) -> dict[str, object] | None:
    """Commit a status change and return its receipt without loading list details."""

    apex = db.get(ApexDomain, apex_domain_id)
    if apex is None:
        return None
    apex.status = status
    receipt = {"id": apex.id, "apex_hostname": apex.apex_hostname, "status": status.value}
    db.commit()
    return receipt


def _domain_item(
    row: ApexDomain, policy: AuthoringPolicy, state: str, pending_package: int | None,
    waiting: bool, has_writer: bool, blacklisted: bool,
) -> dict[str, object]:
    return {
        "id": row.id,
        "apex_hostname": row.apex_hostname,
        "status": row.status.value,
        "site_ai_package_id": row.site_ai_package_id,
        "pending_site_ai_package_id": pending_package,
        "site_ai_package_waiting": waiting,
        "site_ai_package_has_writer": has_writer,
        "blacklisted": blacklisted,
        "route_state": "unavailable" if blacklisted else state,
        "success_count": row.success_count,
        "failure_count": row.failure_count,
        "automatic_authoring_count": row.automatic_authoring_count,
        "score": policy.score(
            package_id=row.site_ai_package_id, successes=row.success_count, failures=row.failure_count,
        ),
        "next_threshold": policy.threshold_for(row.automatic_authoring_count),
    }
