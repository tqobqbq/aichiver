from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.site_ai.workflow.delete.models import DeleteTicket
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.workflow.state import STATE_GENERATING
from aichiver.site_ai.workflow.store.store import WorkflowStore

NOW = datetime(2026, 8, 4, tzinfo=UTC)


def package(maker, package_id: int, *, is_active: bool = True) -> None:
    with maker.begin() as db:
        db.add(
            SiteAiPackage(
                id=package_id,
                is_active=is_active,
                current_commit_oid=(
                    f"package-{package_id}-commit"
                    if is_active and package_id != 0
                    else None
                ),
            )
        )


def apex(
    maker,
    hostname: str,
    *,
    current: int,
    pending: int | None = None,
    waiting: bool = False,
) -> int:
    with maker.begin() as db:
        row = ApexDomain(
            apex_hostname=hostname,
            site_ai_package_id=current,
            pending_site_ai_package_id=pending,
            site_ai_package_waiting=waiting,
        )
        db.add(row)
        db.flush()
        return int(row.id)


def fence(maker, package_id: int, replacements=None):
    with maker.begin() as db:
        return PackageDeleteStore(db).fence(package_id, replacements)


def plan(maker, ticket: DeleteTicket):
    with maker.begin() as db:
        return PackageDeleteStore(db).plan_replacements(ticket)


def claim(store: WorkflowStore, job_id: int, *, state: str = STATE_GENERATING):
    return store.take_claim(
        job_id,
        owner="worker",
        now=NOW,
        expires_at=NOW + timedelta(minutes=5),
        states=(state,),
    )


def database_state(maker) -> tuple[tuple[tuple[object, ...], ...], ...]:
    """Snapshot every delete-protocol row, including mutation timestamps."""

    with maker() as db:
        return tuple(
            tuple(
                tuple(row)
                for row in db.execute(
                    text(
                        f'SELECT {", ".join(f"\"{column.name}\"" for column in model.__table__.columns)} '
                        f'FROM "{model.__tablename__}" ORDER BY id'
                    )
                ).all()
            )
            for model in (SiteAiPackage, ApexDomain, LlmJob)
        )


__all__ = [
    "NOW",
    "apex",
    "claim",
    "database_state",
    "fence",
    "package",
    "plan",
]
