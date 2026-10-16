"""Apex-domain blacklist loaded once from PostgreSQL at startup."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import ApexBlacklistEntry, ApexDomain
from aichiver.url_identity import canonical_wire_url, extract_apex_domain


class ApexBlacklist:
    """Immutable set of blocked apex hostnames; database edits apply on restart."""

    __slots__ = ("_apexes",)

    def __init__(self, apexes: Iterable[str] = ()) -> None:
        self._apexes = frozenset(apexes)

    @classmethod
    def load(cls, db: Session) -> ApexBlacklist:
        return cls(db.scalars(
            select(ApexDomain.apex_hostname)
            .join(ApexBlacklistEntry, ApexBlacklistEntry.apex_domain_id == ApexDomain.id)
        ))

    def matches(self, url: str) -> bool:
        return extract_apex_domain(canonical_wire_url(url)) in self._apexes


__all__ = ["ApexBlacklist"]
