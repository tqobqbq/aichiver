from __future__ import annotations

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from webarchiver.capture.escalation.credentials import build_credential_encryption_status
from webarchiver.db.models import ApexCredential, ApexDomain, SiteAiPackage
from webarchiver.settings import Settings


@pytest.fixture()
def db(postgres_database_engine: Engine):
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.flush()
        session.add(ApexDomain(id=1, apex_hostname="one.example"))
        session.commit()
        yield session


def test_credential_encryption_status_reports_key_source_and_count(db: Session) -> None:
    db.add(
        ApexCredential(
            apex_domain_id=1,
            login_url="https://x/login",
            username_enc="ciphertext",
            secret_enc="ciphertext",
        )
    )
    db.commit()
    explicit = build_credential_encryption_status(
        db, Settings(credential_encryption_key="k" * 32)
    )
    fallback = build_credential_encryption_status(
        db, Settings(secret_key="z" * 40)
    )
    db.query(ApexCredential).delete()
    db.commit()
    unused = build_credential_encryption_status(db, Settings(secret_key="z" * 40))

    assert explicit["status"] == "ready"
    assert explicit["key_source"] == "credential_encryption_key"
    assert explicit["active_credential_count"] == 1
    assert fallback["status"] == "warning"
    assert fallback["key_source"] == "secret_key_fallback"
    assert unused["status"] == "unused"
