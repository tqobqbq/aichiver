from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.codebooks import request_method_codes, scheme_codes
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import Base, engine
from webarchiver.site_ai.routing import DEFAULT_ROUTE_SCRIPT_ID


def create_tables() -> None:
    Base.metadata.create_all(bind=engine)


def ensure_codebooks(db: Session) -> None:
    scheme_codes.get_or_create(db, "http")
    scheme_codes.get_or_create(db, "https")
    request_method_codes.get_or_create(db, "get")
    request_method_codes.get_or_create(db, "post")
    db.commit()


def ensure_seed_script_registration(db: Session, script_path: str) -> CrawlerScript:
    row = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if row:
        if row.reviewed_at is None and row.is_active:
            row.is_active = False
            db.commit()
        return row
    row = CrawlerScript(script_path=script_path, status=ScriptStatus.TRIAL, is_active=False)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def ensure_default_route_script_registration(db: Session, scripts_root: str | Path) -> CrawlerScript:
    """Register the executable default route package at ``site_packages/0``.

    Identity and path conflicts fail closed. In particular, a nonzero primary key
    that already owns the canonical path is never rewritten to zero.
    """
    script_path = str(Path(scripts_root) / "site_packages" / str(DEFAULT_ROUTE_SCRIPT_ID) / "0.py")
    row = db.query(CrawlerScript).filter(CrawlerScript.id == DEFAULT_ROUTE_SCRIPT_ID).one_or_none()
    if row is not None:
        if row.script_path != script_path:
            raise RuntimeError(
                f"script id 0 is already registered to a different path: {row.script_path}"
            )
        row.status = ScriptStatus.ACTIVE
        row.is_active = True
        db.commit()
        return row
    existing_path = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if existing_path is not None:
        raise RuntimeError(
            f"default route path is already registered to script id {existing_path.id}"
        )
    row = CrawlerScript(
        id=DEFAULT_ROUTE_SCRIPT_ID,
        script_path=script_path,
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


__all__ = [
    "create_tables",
    "ensure_codebooks",
    "ensure_default_route_script_registration",
    "ensure_seed_script_registration",
]
