"""The one hostname-to-ID registry, committed before dependent business work.

An apex identity is permanent infrastructure. Registering one does not admit a
URL, bind a generated package or schedule authoring. Its independent commit lets
outbound quota transactions use the same ID while validation rolls back its
business transaction.
"""

from collections.abc import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from aichiver.db.batching import sql_batches
from aichiver.db.models import ApexDomain


def apex_hostnames(db: Session, identities: Iterable[int]) -> dict[int, str]:
    """Project registered domain names for a batch of integer references."""
    return {
        identity: hostname
        for batch in sql_batches(sorted(set(identities)))
        for identity, hostname in db.execute(
            select(ApexDomain.id, ApexDomain.apex_hostname)
            .where(ApexDomain.id.in_(batch))
        )
    }


def apex_ids(db: Session, hostnames: Sequence[str]) -> dict[str, int]:
    """Read canonical hostname identities without creating anything."""
    return {
        hostname: identity
        for batch in sql_batches(sorted(set(hostnames)))
        for hostname, identity in db.execute(
            select(ApexDomain.apex_hostname, ApexDomain.id)
            .where(ApexDomain.apex_hostname.in_(batch))
        )
    }


def intern_apex_ids(db: Session, hostnames: Sequence[str]) -> dict[str, int]:
    """Resolve identities inside an identity/quota transaction owned by the caller."""
    found = apex_ids(db, hostnames)
    missing = sorted(set(hostnames) - found.keys())
    for batch in sql_batches(missing):
        found.update(db.execute(
            insert(ApexDomain).values([{"apex_hostname": name} for name in batch])
            .on_conflict_do_nothing(constraint="uq_apex_domain_host")
            .returning(ApexDomain.apex_hostname, ApexDomain.id)
        ).all())
    if missing:
        found.update(apex_ids(db, [name for name in missing if name not in found]))
    return found


def ensure_apex_ids(db: Session, hostnames: Sequence[str]) -> dict[str, int]:
    """Commit missing identities separately; never commit the caller's business work."""
    found = apex_ids(db, hostnames)
    missing = sorted(set(hostnames) - found.keys())
    if missing:
        with Session(db.get_bind().engine) as registry, registry.begin():
            found.update(intern_apex_ids(registry, missing))
    return found
