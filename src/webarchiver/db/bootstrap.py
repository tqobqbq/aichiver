from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.codebooks import request_method_codes, scheme_codes
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import Base, engine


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
