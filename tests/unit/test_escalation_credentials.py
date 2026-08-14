from __future__ import annotations

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from webarchiver.capture.escalation import credentials
from webarchiver.capture.escalation.credentials import build_credential_encryption_status
from webarchiver.db.models import ApexCredential, ApexDomain, SiteAiPackage
from webarchiver.settings import Settings


@pytest.fixture()
def db(postgres_database_engine: Engine):
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.flush()
        session.add_all(
            [
                ApexDomain(id=1, apex_hostname="one.example"),
                ApexDomain(id=7, apex_hostname="seven.example"),
            ]
        )
        session.commit()
        yield session


def test_encrypt_decrypt_round_trip() -> None:
    token = credentials.encrypt("hunter2")
    assert token != "hunter2"
    assert credentials.decrypt(token) == "hunter2"


def test_ciphertext_is_not_plaintext_and_decrypts_back() -> None:
    secret = "p@ss w0rd with spaces"
    token = credentials.encrypt(secret)
    assert secret not in token
    assert credentials.decrypt(token) == secret


def test_store_and_load_credential_never_persists_plaintext(db: Session) -> None:
    credentials.store_credential(
        db,
        apex_domain_id=7,
        login_url="https://example.com/login",
        username="alice",
        secret="s3cret",
        username_field="email",
        password_field="password",
        extra_fields={"csrf": "tok"},
        success_markers=["logout", "my account"],
    )
    db.commit()
    row = db.query(ApexCredential).one()
    assert "alice" not in row.username_enc
    assert "s3cret" not in row.secret_enc

    cred = credentials.load_credential(db, 7)
    assert cred is not None
    assert cred.username == "alice"
    assert cred.secret == "s3cret"
    assert cred.username_field == "email"
    assert cred.extra_fields == {"csrf": "tok"}
    assert cred.success_markers == ["logout", "my account"]


def test_store_credential_upserts_single_row(db: Session) -> None:
    credentials.store_credential(db, apex_domain_id=1, login_url="https://x/login", username="a", secret="1")
    credentials.store_credential(db, apex_domain_id=1, login_url="https://x/login2", username="b", secret="2")
    db.commit()
    rows = db.query(ApexCredential).filter(ApexCredential.apex_domain_id == 1).all()
    assert len(rows) == 1
    assert credentials.load_credential(db, 1).username == "b"
    assert credentials.load_credential(db, 1).login_url == "https://x/login2"


def test_deleted_credential_is_removed_and_can_be_recreated(db: Session) -> None:
    original = credentials.store_credential(
        db,
        apex_domain_id=1,
        login_url="https://x/login",
        username="a",
        secret="1",
    )
    db.commit()

    db.delete(original)
    db.commit()
    assert db.query(ApexCredential).count() == 0

    replacement = credentials.store_credential(
        db,
        apex_domain_id=1,
        login_url="https://x/login2",
        username="b",
        secret="2",
    )
    db.commit()

    assert db.query(ApexCredential).one() is replacement
    assert credentials.load_credential(db, 1).username == "b"


def test_load_missing_credential_returns_none(db: Session) -> None:
    assert credentials.load_credential(db, 999) is None


def test_credential_encryption_status_reports_key_source_and_count(db: Session) -> None:
    credentials.store_credential(db, apex_domain_id=1, login_url="https://x/login", username="a", secret="1")
    db.commit()
    explicit = build_credential_encryption_status(db, Settings(credential_encryption_key="k" * 32))
    fallback = build_credential_encryption_status(db, Settings(secret_key="z" * 40))
    db.query(ApexCredential).delete()
    db.commit()
    unused = build_credential_encryption_status(db, Settings(secret_key="z" * 40))

    assert explicit["status"] == "ready"
    assert explicit["key_source"] == "credential_encryption_key"
    assert explicit["active_credential_count"] == 1
    assert fallback["status"] == "warning"
    assert fallback["key_source"] == "secret_key_fallback"
    assert unused["status"] == "unused"
