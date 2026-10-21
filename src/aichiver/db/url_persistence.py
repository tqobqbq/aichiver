"""Canonical URL identity projection and batched domain/URL/state creation.

Every producer of persisted GET URL identity — trusted package submissions and
archive ingress alike — funnels through this module, so normalization, the
apex -> full-domain -> URL lock hierarchy, digest-collision detection and the
1:1 state invariant all have exactly one implementation.  Each step issues a
fixed number of statements per batch instead of one round trip per URL.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.orm import Session
from sqlalchemy.sql import Executable

from aichiver.db.models import ApexDomain, ContentTypeCode, FullDomain, GetUrl, GetUrlState, PostUrl
from aichiver.db.codebooks import content_type_code
from aichiver.db.concurrency import add_or_get_on_conflict
from aichiver.url_identity import UrlIdentity, url_identity

_RowT = TypeVar("_RowT")


class UrlIdentityCollisionError(RuntimeError):
    """A persisted path digest belongs to different request-target text."""


class UrlStateMissingError(RuntimeError):
    """A persisted GET URL lost its 1:1 scheduling state row."""


class UrlIdentityRaceError(RuntimeError):
    """A conflicting identity stayed invisible after a suppressed insert."""


@dataclass(frozen=True, slots=True)
class InitialUrlState:
    """Scores written only when this call inserts the GET URL row itself."""

    score: int
    topic_score: int
    one_hop_score: int | None
    uncertainty: int
    discovery_score: int | None = None


@dataclass(frozen=True, slots=True)
class UrlCreation:
    """One canonical URL to persist plus the state seeded on insert only."""

    identity: UrlIdentity
    initial_state: InitialUrlState | None = None


@dataclass(frozen=True, slots=True)
class PersistedUrl:
    """One resolved GET URL row and whether this call created it."""

    row: GetUrl
    inserted: bool


def get_or_create_urls(
    db: Session,
    creations: Sequence[UrlCreation],
    *,
    lock_state: bool = False,
) -> list[PersistedUrl]:
    """Resolve every canonical GET URL, returning rows aligned to ``creations``.

    Distinct URLs are written in lock-hierarchy order so concurrent batches
    cannot deadlock against each other, and an initial state is applied only to
    rows this call actually inserted.  A concurrent winner is absorbed by ON
    CONFLICT DO NOTHING rather than by an exception, so losing one candidate
    never discards the rows this batch already wrote.  Inserting, verifying
    and seeding state form one SAVEPOINT, so any failure discards this batch's
    new GET URLs with it and leaves the root usable without a stateless row.
    """

    unique: dict[str, UrlCreation] = {}
    for creation in creations:
        unique.setdefault(creation.identity.canonical_url, creation)
    ordered = sorted(unique.values(), key=lambda item: item.identity.lock_order)
    if not ordered:
        return []

    identities = [item.identity for item in ordered]
    domains = get_or_create_full_domains(db, identities)
    keys = [
        (int(domain.id), identity.is_https, identity.digest)
        for identity, domain in zip(identities, domains, strict=True)
    ]
    rows = _select_get_urls(db, keys)
    missing = [key for key in dict.fromkeys(keys) if key not in rows]
    resolved = (
        _insert_and_settle(db, ordered, keys, rows, missing, lock_state=lock_state)
        if missing
        else _settle(db, ordered, keys, rows, frozenset(), lock_state=lock_state)
    )

    by_url = {
        identity.canonical_url: persisted
        for identity, persisted in zip(identities, resolved, strict=True)
    }
    return [by_url[creation.identity.canonical_url] for creation in creations]


def get_or_create_full_domains(
    db: Session,
    identities: Sequence[UrlIdentity],
) -> list[FullDomain]:
    """Return one persisted full-domain row per identity, creating what is new."""

    if not identities:
        return []
    apexes = _get_or_create_apex_domains(
        db,
        [identity.apex_hostname for identity in identities],
    )
    keys = [
        (
            int(_resolved(apexes.get(identity.apex_hostname), "apex domain").id),
            identity.subdomain,
        )
        for identity in identities
    ]
    rows = _select_full_domains(db, keys)
    missing = [key for key in dict.fromkeys(keys) if key not in rows]
    if missing:
        created = _insert_missing(
            db,
            postgresql_insert(FullDomain)
            .values(
                [
                    {"apex_domain_id": apex_domain_id, "subdomain": subdomain}
                    for apex_domain_id, subdomain in missing
                ]
            )
            .on_conflict_do_nothing(constraint="uq_full_domains_apex_subdomain")
            .returning(FullDomain),
        )
        rows |= {_full_domain_key(row): row for row in created}
        if len(created) < len(missing):
            rows |= _select_full_domains(
                db, [key for key in missing if key not in rows]
            )
    return [_resolved(rows.get(key), "full domain") for key in keys]


def resolve_full_domains(
    db: Session,
    identities: Sequence[UrlIdentity],
) -> list[FullDomain | None]:
    """Read the full-domain row of every identity without creating any row."""

    if not identities:
        return []
    apexes = _select_apex_domains(
        db,
        [identity.apex_hostname for identity in identities],
    )
    keys = [
        None
        if (apex := apexes.get(identity.apex_hostname)) is None
        else (int(apex.id), identity.subdomain)
        for identity in identities
    ]
    rows = _select_full_domains(db, [key for key in keys if key is not None])
    return [None if key is None else rows.get(key) for key in keys]


def _get_or_create_apex_domains(
    db: Session,
    hostnames: Sequence[str],
) -> dict[str, ApexDomain]:
    rows = _select_apex_domains(db, hostnames)
    missing = [name for name in dict.fromkeys(hostnames) if name not in rows]
    if missing:
        created = _insert_missing(
            db,
            postgresql_insert(ApexDomain)
            .values([{"apex_hostname": name} for name in missing])
            .on_conflict_do_nothing(constraint="uq_apex_domain_host")
            .returning(ApexDomain),
        )
        rows |= {str(row.apex_hostname): row for row in created}
        if len(created) < len(missing):
            rows |= _select_apex_domains(
                db, [name for name in missing if name not in rows]
            )
    return rows


def _select_apex_domains(
    db: Session,
    hostnames: Sequence[str],
) -> dict[str, ApexDomain]:
    if not hostnames:
        return {}
    return {
        str(row.apex_hostname): row
        for row in db.scalars(
            select(ApexDomain).where(ApexDomain.apex_hostname.in_(set(hostnames)))
        )
    }


def _select_full_domains(
    db: Session,
    keys: Sequence[tuple[int, str | None]],
) -> dict[tuple[int, str | None], FullDomain]:
    named = {key for key in keys if key[1] is not None}
    rootless = {apex_id for apex_id, subdomain in keys if subdomain is None}
    conditions = []
    if named:
        conditions.append(
            tuple_(FullDomain.apex_domain_id, FullDomain.subdomain).in_(named)
        )
    if rootless:
        # A NULL subdomain never matches a tuple IN comparison, so the apex
        # roots of this batch need their own explicit predicate.
        conditions.append(
            and_(
                FullDomain.apex_domain_id.in_(rootless),
                FullDomain.subdomain.is_(None),
            )
        )
    if not conditions:
        return {}
    return {
        _full_domain_key(row): row
        for row in db.scalars(select(FullDomain).where(or_(*conditions)))
    }


def _select_get_urls(
    db: Session,
    keys: Sequence[tuple[int, bool, UUID]],
) -> dict[tuple[int, bool, UUID], GetUrl]:
    if not keys:
        return {}
    return {
        _get_url_key(row): row
        for row in db.scalars(
            select(GetUrl).where(
                tuple_(
                    GetUrl.full_domain_id,
                    GetUrl.is_https,
                    GetUrl.path_digest,
                ).in_(set(keys))
            )
        )
    }


def _insert_missing(db: Session, statement: Executable) -> list[Any]:
    """Insert the domain identities this batch still lacks, returning only new rows.

    A suppressed unique conflict is not a failure, so losing one identity to a
    concurrent writer never discards the rows this batch already wrote.  Any
    other integrity failure stays inside its own SAVEPOINT and leaves the root
    usable.  Domains are standalone get-or-create identities without a 1:1
    companion row, so they may outlive a later failure of the URL batch.
    """

    with db.begin_nested():
        return db.scalars(statement).all()


def _full_domain_key(row: FullDomain) -> tuple[int, str | None]:
    return int(row.apex_domain_id), row.subdomain


def _get_url_key(row: GetUrl) -> tuple[int, bool, UUID]:
    return int(row.full_domain_id), bool(row.is_https), row.path_digest


def _insert_and_settle(
    db: Session,
    creations: Sequence[UrlCreation],
    keys: Sequence[tuple[int, bool, UUID]],
    rows: dict[tuple[int, bool, UUID], GetUrl],
    missing: Sequence[tuple[int, bool, UUID]],
    *,
    lock_state: bool,
) -> list[PersistedUrl]:
    """Insert missing GET URLs and seed their state as one atomic unit.

    The 1:1 state invariant has no foreign key behind it, so a failed
    verification must never leave a freshly inserted URL behind in a root
    transaction that a trusted script may still commit.
    """

    paths = {
        key: creation.identity.path
        for key, creation in zip(keys, creations, strict=True)
    }
    with db.begin_nested():
        created = db.scalars(
            postgresql_insert(GetUrl)
            .values(
                [
                    {
                        "full_domain_id": full_domain_id,
                        "is_https": is_https,
                        "path_digest": digest,
                        "path": paths[(full_domain_id, is_https, digest)],
                    }
                    for full_domain_id, is_https, digest in missing
                ]
            )
            .on_conflict_do_nothing(constraint="uq_get_urls_identity")
            .returning(GetUrl)
        ).all()
        rows = rows | {_get_url_key(row): row for row in created}
        if len(created) < len(missing):
            rows |= _select_get_urls(db, [key for key in missing if key not in rows])
        return _settle(
            db, creations, keys, rows, frozenset(int(row.id) for row in created),
            lock_state=lock_state,
        )


def _settle(
    db: Session,
    creations: Sequence[UrlCreation],
    keys: Sequence[tuple[int, bool, UUID]],
    rows: dict[tuple[int, bool, UUID], GetUrl],
    inserted_ids: frozenset[int],
    *,
    lock_state: bool,
) -> list[PersistedUrl]:
    """Verify every resolved row, then seed state for the ones just inserted."""

    resolved: list[PersistedUrl] = []
    for creation, key in zip(creations, keys, strict=True):
        row = _resolved(rows.get(key), "GET URL")
        if row.path != creation.identity.path:
            raise UrlIdentityCollisionError(
                "URL path digest collision does not match persisted path text"
            )
        resolved.append(PersistedUrl(row=row, inserted=int(row.id) in inserted_ids))
    existing = [
        int(persisted.row.id) for persisted in resolved if not persisted.inserted
    ]
    if existing:
        statement = select(GetUrlState.url_id).where(GetUrlState.url_id.in_(existing))
        if lock_state:
            statement = statement.order_by(GetUrlState.url_id).with_for_update()
        present = set(db.scalars(statement))
        orphan = next((url_id for url_id in existing if url_id not in present), None)
        if orphan is not None:
            raise UrlStateMissingError(
                f"persisted GET URL {orphan} is missing its 1:1 state row"
            )
    seeded = [
        _state_row(int(persisted.row.id), creation.initial_state)
        for creation, persisted in zip(creations, resolved, strict=True)
        if persisted.inserted
    ]
    if seeded:
        db.add_all(seeded)
        db.flush()
    return resolved


def _resolved(row: _RowT | None, label: str) -> _RowT:
    if row is None:
        raise UrlIdentityRaceError(
            f"conflicting {label} stayed invisible after a suppressed insert"
        )
    return row


def _state_row(url_id: int, initial: InitialUrlState | None) -> GetUrlState:
    if initial is None:
        return GetUrlState(url_id=url_id)
    return GetUrlState(
        url_id=url_id,
        score=initial.score,
        topic_score=initial.topic_score,
        one_hop_score=initial.one_hop_score,
        discovery_score=initial.discovery_score,
        uncertainty=initial.uncertainty,
    )


def find_get_url_by_identity(
    db,
    url: str | UrlIdentity,
) -> GetUrl | None:
    """Find a canonical GET identity without creating or updating rows."""

    identity = url if isinstance(url, UrlIdentity) else url_identity(url)
    with db.no_autoflush:
        return (
            db.query(GetUrl)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .filter(
                ApexDomain.apex_hostname == identity.apex_hostname,
                FullDomain.subdomain == identity.subdomain,
                GetUrl.is_https.is_(identity.is_https),
                GetUrl.path_digest == identity.digest,
                GetUrl.path == identity.path,
            )
            .one_or_none()
        )


def find_post_url_by_identity(
    db,
    url: str | UrlIdentity,
    request_content_type: str,
) -> PostUrl | None:
    """Find a POST endpoint using its already-normalized Content-Type identity."""

    identity = url if isinstance(url, UrlIdentity) else url_identity(url)
    with db.no_autoflush:
        return (
            db.query(PostUrl)
            .join(FullDomain, FullDomain.id == PostUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .join(
                ContentTypeCode,
                ContentTypeCode.id == PostUrl.request_content_type_code,
            )
            .filter(
                ApexDomain.apex_hostname == identity.apex_hostname,
                FullDomain.subdomain == identity.subdomain,
                PostUrl.is_https.is_(identity.is_https),
                PostUrl.path_digest == identity.digest,
                PostUrl.path == identity.path,
                ContentTypeCode.name == request_content_type,
            )
            .one_or_none()
        )


def get_or_create_url(db, url: str | UrlIdentity, *, lock_state: bool = False) -> GetUrl:
    """Resolve a GET identity, optionally locking state before Capture writes."""

    identity = url if isinstance(url, UrlIdentity) else url_identity(url)
    return get_or_create_urls(db, (UrlCreation(identity),), lock_state=lock_state)[0].row


def get_or_create_post_url(db, url: str | UrlIdentity, *, request_content_type: str) -> PostUrl:
    """Resolve and lock a POST endpoint for request-specific Capture writing."""

    identity = url if isinstance(url, UrlIdentity) else url_identity(url)
    full_domain = get_or_create_full_domains(db, (identity,))[0]
    request_code = content_type_code(db, request_content_type)

    def lookup():
        return (
            db.query(PostUrl)
            .filter(
                PostUrl.full_domain_id == full_domain.id,
                PostUrl.is_https.is_(identity.is_https),
                PostUrl.path_digest == identity.digest,
                PostUrl.path == identity.path,
                PostUrl.request_content_type_code == request_code,
            )
            .with_for_update()
            .one_or_none()
        )

    row = lookup()
    if row is None:
        row = add_or_get_on_conflict(
            db,
            PostUrl(
                full_domain_id=full_domain.id,
                is_https=identity.is_https,
                path_digest=identity.digest,
                path=identity.path,
                request_content_type_code=request_code,
            ),
            lookup,
        )
    return row
