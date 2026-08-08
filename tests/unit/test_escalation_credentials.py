from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.capture.escalation import credentials
from webarchiver.capture.escalation.credentials import build_credential_encryption_status
from webarchiver.db.models import ApexCredential
from webarchiver.db.models import Base
from webarchiver.settings import Settings


def _memory_session():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def test_encrypt_decrypt_round_trip() -> None:
    token = credentials.encrypt("hunter2")
    assert token != "hunter2"
    assert credentials.decrypt(token) == "hunter2"


def test_ciphertext_is_not_plaintext_and_decrypts_back() -> None:
    secret = "p@ss w0rd with spaces"
    token = credentials.encrypt(secret)
    assert secret not in token
    assert credentials.decrypt(token) == secret


def test_store_and_load_credential_never_persists_plaintext() -> None:
    db, engine = _memory_session()
    try:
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
    finally:
        db.close()
        engine.dispose()


def test_store_credential_upserts_single_row() -> None:
    db, engine = _memory_session()
    try:
        credentials.store_credential(db, apex_domain_id=1, login_url="https://x/login", username="a", secret="1")
        credentials.store_credential(db, apex_domain_id=1, login_url="https://x/login2", username="b", secret="2")
        db.commit()
        rows = db.query(ApexCredential).filter(ApexCredential.apex_domain_id == 1).all()
        assert len(rows) == 1
        assert credentials.load_credential(db, 1).username == "b"
        assert credentials.load_credential(db, 1).login_url == "https://x/login2"
    finally:
        db.close()
        engine.dispose()


def test_deleted_credential_is_removed_and_can_be_recreated() -> None:
    db, engine = _memory_session()
    try:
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
    finally:
        db.close()
        engine.dispose()


def test_load_missing_credential_returns_none() -> None:
    db, engine = _memory_session()
    try:
        assert credentials.load_credential(db, 999) is None
    finally:
        db.close()
        engine.dispose()


def test_credential_encryption_status_reports_key_source_and_count() -> None:
    db, engine = _memory_session()
    try:
        credentials.store_credential(db, apex_domain_id=1, login_url="https://x/login", username="a", secret="1")
        db.commit()
        explicit = build_credential_encryption_status(db, Settings(credential_encryption_key="k" * 32))
        fallback = build_credential_encryption_status(db, Settings(secret_key="z" * 40))
        empty_db, empty_engine = _memory_session()
        try:
            unused = build_credential_encryption_status(empty_db, Settings(secret_key="z" * 40))
        finally:
            empty_db.close()
            empty_engine.dispose()

        assert explicit["status"] == "ready"
        assert explicit["key_source"] == "credential_encryption_key"
        assert explicit["active_credential_count"] == 1
        assert fallback["status"] == "warning"
        assert fallback["key_source"] == "secret_key_fallback"
        assert unused["status"] == "unused"
    finally:
        db.close()
        engine.dispose()
