"""Live apex-domain blacklist, read in the current SDK operation."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import ApexBlacklistEntry, ApexDomain
from aichiver.url_identity import canonical_wire_url, extract_apex_domain


class ApexBlacklist:
    """Committed changes apply to the next check, including resident packages."""

    __slots__ = ("_session",)

    def __init__(self, session: Session) -> None:
        self._session = session

    def matches(self, url: str) -> bool:
        hostname = extract_apex_domain(canonical_wire_url(url))
        return self._session.scalar(select(ApexBlacklistEntry.apex_domain_id).join(
            ApexDomain, ApexDomain.id == ApexBlacklistEntry.apex_domain_id,
        ).where(ApexDomain.apex_hostname == hostname)) is not None


__all__ = ["ApexBlacklist"]
