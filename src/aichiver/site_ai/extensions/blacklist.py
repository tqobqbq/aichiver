"""Process-local apex-domain blacklist loaded once from PostgreSQL."""

from __future__ import annotations

from collections.abc import Iterable
from threading import RLock
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.db.models import ApexBlacklistEntry, ApexDomain
from aichiver.scheduler.domain_identity import extract_apex_domain
from aichiver.url_identity import canonical_wire_url


class ApexBlacklist:
    """Immutable in-memory set of blocked registrable apex hostnames."""

    __slots__ = ("_apexes",)

    def __init__(self, apexes: Iterable[str] = ()) -> None:
        self._apexes = frozenset(_normalize_persisted_apex(value) for value in apexes)

    def matches(self, url: str) -> bool:
        canonical = canonical_wire_url(url)
        apex = extract_apex_domain(canonical)
        return bool(apex) and apex in self._apexes

    def __contains__(self, apex_hostname: object) -> bool:
        return isinstance(apex_hostname, str) and apex_hostname in self._apexes

    def __len__(self) -> int:
        return len(self._apexes)


_SINGLETON: ApexBlacklist | None = None
_SINGLETON_LOCK = RLock()


def load_apex_blacklist(db: Session) -> ApexBlacklist:
    """Load and publish the one blacklist snapshot for this process.

    Repeated calls return the same object without another database query.
    Database changes intentionally become visible only after process restart.
    """

    if not isinstance(db, Session):
        raise TypeError("blacklist loader requires a SQLAlchemy Session")
    global _SINGLETON
    with _SINGLETON_LOCK:
        if _SINGLETON is None:
            apexes = db.scalars(
                select(ApexDomain.apex_hostname)
                .join(
                    ApexBlacklistEntry,
                    ApexBlacklistEntry.apex_domain_id == ApexDomain.id,
                )
                .order_by(ApexDomain.apex_hostname.asc())
            ).all()
            _SINGLETON = ApexBlacklist(apexes)
        return _SINGLETON


def _normalize_persisted_apex(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("blacklisted apex hostname must be non-empty text")
    canonical = canonical_wire_url(f"https://{value.strip().rstrip('.')}/")
    hostname = (urlsplit(canonical).hostname or "").lower()
    apex = extract_apex_domain(canonical)
    if not apex or hostname != apex:
        raise ValueError(
            f"blacklisted hostname must itself be a registrable apex: {value!r}"
        )
    return apex


__all__ = ["ApexBlacklist", "load_apex_blacklist"]
