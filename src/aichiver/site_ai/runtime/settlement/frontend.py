"""Render selection validation for package-provided frontend rendering."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, FullDomain, SiteAiPackage
from aichiver.replay import capture_lookup
from aichiver.site_ai.runtime.protocol.operations import RenderOperation
from aichiver.site_ai.runtime.settlement.errors import OperationSelectionConflict
from aichiver.site_ai.runtime.settlement.models import RenderBinding
from aichiver.url_identity import canonical_wire_url


def load_render(session: Session, operation: RenderOperation) -> RenderBinding:
    if type(operation) is not RenderOperation:
        raise TypeError("operation must be RenderOperation")
    selected = capture_lookup.capture_selection(
        session,
        capture_kind=operation.capture.kind,
        capture_id=operation.capture.id,
    )
    if selected is None:
        raise LookupError(
            f"capture does not exist: {operation.capture.kind}:{operation.capture.id}"
        )
    if canonical_wire_url(selected.original_url) != operation.url:
        raise OperationSelectionConflict(
            "render capture does not belong to the requested URL"
        )
    route = session.execute(
        select(
            ApexDomain.id,
            ApexDomain.apex_hostname,
            ApexDomain.site_ai_package_id,
            ApexDomain.status,
            ApexDomain.site_ai_package_waiting,
            SiteAiPackage.is_active,
        )
        .join(FullDomain, FullDomain.apex_domain_id == ApexDomain.id)
        .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
        .where(FullDomain.id == int(selected.url.full_domain_id))
    ).one_or_none()
    if route is None:
        raise OperationSelectionConflict("render URL route no longer exists")
    if (
        route.status != ApexDomainStatus.ACTIVE
        or route.site_ai_package_waiting is not False
        or route.is_active is not True
    ):
        raise OperationSelectionConflict("render URL route is not active")
    return RenderBinding(
        package_id=int(route.site_ai_package_id),
        apex_domain_id=int(route.id),
        apex_hostname=str(route.apex_hostname),
    )


def require_render_binding(value: object) -> RenderBinding:
    if type(value) is not RenderBinding:
        raise TypeError("load_render must return RenderBinding")
    return value


__all__ = ["load_render", "require_render_binding"]
