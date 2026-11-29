"""One read model for package execution and apex binding workflows."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from sqlalchemy import and_, case, or_, select
from sqlalchemy.orm import Session

from aichiver.authoring.state import OP_REPAIR, UNFINISHED_JOB_STATES, WRITING_JOB_STATES
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.batching import sql_batches
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, AuthoringWorkflow, SiteAiPackage
from aichiver.packages.contracts import Invocation, RouteState
from aichiver.url_identity import extract_apex_domain

APEX_JOB = (AuthoringWorkflow.apex_domain_id == ApexDomain.id, AuthoringWorkflow.operation != OP_REPAIR,
            AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES))
PACKAGE_JOB = (AuthoringWorkflow.target_package_id == SiteAiPackage.id, AuthoringWorkflow.state.in_(UNFINISHED_JOB_STATES))
APEX_WAITING = select(AuthoringWorkflow.id).where(*APEX_JOB).correlate(ApexDomain).exists()
APEX_PENDING_PACKAGE = select(AuthoringWorkflow.target_package_id).where(*APEX_JOB).correlate(ApexDomain).scalar_subquery()
APEX_MODIFYING = select(AuthoringWorkflow.id).where(
    *APEX_JOB, AuthoringWorkflow.target_package_id.is_not(None), AuthoringWorkflow.state.in_(WRITING_JOB_STATES),
).correlate(ApexDomain).exists()
PACKAGE_HAS_RELEASE = or_(SiteAiPackage.id == 0, SiteAiPackage.current_commit_oid.is_not(None))
PACKAGE_WRITER = select(AuthoringWorkflow.id).where(*PACKAGE_JOB).correlate(SiteAiPackage).exists()
PACKAGE_MODIFYING = select(AuthoringWorkflow.id).where(
    *PACKAGE_JOB, AuthoringWorkflow.state.in_(WRITING_JOB_STATES),
).correlate(SiteAiPackage).exists()
PACKAGE_STATE = case(
    (PACKAGE_MODIFYING, "modifying"),
    (~PACKAGE_HAS_RELEASE, "unavailable"),
    (or_(SiteAiPackage.runtime_paused.is_(True), PACKAGE_WRITER), "waiting"),
    else_="ready",
)
PACKAGE_PROCESSABLE = and_(
    PACKAGE_HAS_RELEASE,
    SiteAiPackage.runtime_paused.is_(False),
    ~PACKAGE_WRITER,
)
APEX_NOT_BLACKLISTED = ~select(ApexBlacklistEntry.apex_domain_id).where(
    ApexBlacklistEntry.apex_domain_id == ApexDomain.id,
).correlate(ApexDomain).exists()
APEX_STATE = case(
    (ApexDomain.status != ApexDomainStatus.ACTIVE, "unavailable"),
    (or_(APEX_MODIFYING, PACKAGE_MODIFYING), "modifying"),
    (~PACKAGE_HAS_RELEASE, "unavailable"),
    (APEX_WAITING, "waiting"),
    else_=PACKAGE_STATE,
)
APEX_PROCESSABLE = and_(
    ApexDomain.status == ApexDomainStatus.ACTIVE,
    PACKAGE_PROCESSABLE,
    ~APEX_WAITING,
    APEX_NOT_BLACKLISTED,
)
APEX_ROUTE = select(
    ApexDomain.apex_hostname, ApexDomain.site_ai_package_id,
    APEX_STATE.label("state"), (~APEX_NOT_BLACKLISTED).label("blacklisted"),
    APEX_PENDING_PACKAGE.label("pending"), APEX_WAITING.label("binding_pending"),
).join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)


@dataclass(frozen=True, slots=True)
class ApexRoute:
    package_id: int
    state: RouteState
    blacklisted: bool = False
    pending_package_id: int | None = None
    binding_pending: bool = False


def apex_routes(db: Session, hostnames: Iterable[str]) -> dict[str, ApexRoute]:
    rows = (
        row for batch in sql_batches(dict.fromkeys(hostnames))
        for row in db.execute(APEX_ROUTE.where(ApexDomain.apex_hostname.in_(batch)))
    )
    return {row.apex_hostname: ApexRoute(row.site_ai_package_id, row.state, row.blacklisted,
                                        row.pending, row.binding_pending) for row in rows}


def package_state(db: Session, package_id: int) -> RouteState:
    return db.scalar(select(PACKAGE_STATE).where(SiteAiPackage.id == package_id)) or "unavailable"


class RouteReader:
    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._sessions = session_factory

    def __call__(self, invocation: Invocation) -> RouteState:
        request = invocation.kwargs.get("request")
        apex_id = getattr(request, "apex_domain_id", invocation.kwargs.get("apex_id"))
        hostname = None if apex_id is not None or not invocation.url else extract_apex_domain(invocation.url)
        with self._sessions() as db:
            route = None if apex_id is None and hostname is None else db.execute(APEX_ROUTE.where(
                ApexDomain.id == apex_id if apex_id is not None else ApexDomain.apex_hostname == hostname,
            )).one_or_none()
            if route is None:
                return package_state(db, invocation.package_id)
            current = route.site_ai_package_id == invocation.package_id and not route.blacklisted
            return route.state if current else "unavailable"
