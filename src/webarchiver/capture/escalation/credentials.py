"""Per-apex login credentials, encrypted at rest with Fernet.

Plaintext usernames/secrets exist only transiently in memory (the returned
:class:`LoginCredential`). The DB stores Fernet ciphertext, derived from the
configured ``credential_encryption_key`` or, failing that, the app
``secret_key`` — so tests are hermetic without extra configuration.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field
from functools import lru_cache

from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexCredential
from webarchiver.settings import DEFAULT_SECRET_KEY, Settings, get_settings

_PLACEHOLDER_SECRET_KEYS = {
    DEFAULT_SECRET_KEY,
    "replace-with-at-least-32-random-characters",
}


@lru_cache(maxsize=8)
def _fernet(key_material: str) -> Fernet:
    digest = hashlib.sha256(key_material.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _active_fernet() -> Fernet:
    settings = get_settings()
    return _fernet(settings.credential_encryption_key or settings.secret_key)


def encrypt(plaintext: str) -> str:
    return _active_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    return _active_fernet().decrypt(token.encode("ascii")).decode("utf-8")


@dataclass(slots=True)
class LoginCredential:
    apex_domain_id: int
    login_url: str
    username: str
    secret: str
    login_kind: str = "form_post"
    username_field: str | None = None
    password_field: str | None = None
    extra_fields: dict[str, str] = field(default_factory=dict)
    success_markers: list[str] = field(default_factory=list)

    @property
    def browser_login(self) -> bool:
        return self.login_kind == "browser"


def store_credential(
    db: Session,
    *,
    apex_domain_id: int,
    login_url: str,
    username: str,
    secret: str,
    login_kind: str = "form_post",
    username_field: str | None = None,
    password_field: str | None = None,
    extra_fields: dict[str, str] | None = None,
    success_markers: list[str] | None = None,
) -> ApexCredential:
    """Upsert the single mutable credential row for an apex."""

    row = (
        db.query(ApexCredential)
        .filter(ApexCredential.apex_domain_id == apex_domain_id)
        .one_or_none()
    )
    if row is None:
        row = ApexCredential(apex_domain_id=apex_domain_id, login_url=login_url, username_enc="", secret_enc="")
        db.add(row)
    if login_kind not in {"form_post", "browser"}:
        raise ValueError("login_kind must be form_post or browser")
    row.login_url = login_url
    row.browser_login = login_kind == "browser"
    row.username_field = username_field
    row.password_field = password_field
    row.extra_fields_json = dict(extra_fields) if extra_fields else None
    row.success_markers_json = {"markers": list(success_markers)} if success_markers else None
    row.username_enc = encrypt(username)
    row.secret_enc = encrypt(secret)
    db.flush()
    return row


def load_credential(db: Session, apex_domain_id: int) -> LoginCredential | None:
    row = (
        db.query(ApexCredential)
        .filter(ApexCredential.apex_domain_id == apex_domain_id)
        .one_or_none()
    )
    if row is None:
        return None
    markers = (row.success_markers_json or {}).get("markers") if isinstance(row.success_markers_json, dict) else None
    return LoginCredential(
        apex_domain_id=apex_domain_id,
        login_url=row.login_url,
        username=decrypt(row.username_enc),
        secret=decrypt(row.secret_enc),
        login_kind="browser" if row.browser_login else "form_post",
        username_field=row.username_field,
        password_field=row.password_field,
        extra_fields=dict(row.extra_fields_json) if isinstance(row.extra_fields_json, dict) else {},
        success_markers=list(markers) if isinstance(markers, list) else [],
    )


def build_credential_encryption_status(db: Session, settings: Settings | None = None) -> dict[str, object]:
    settings = settings or get_settings()
    active_count = (
        db.query(ApexCredential)
        .count()
    )
    explicit_key = _configured(settings.credential_encryption_key)
    secret_key = _configured(settings.secret_key)
    placeholder_secret = secret_key in _PLACEHOLDER_SECRET_KEYS if secret_key is not None else True
    if explicit_key is not None:
        status = "ready"
        reason = None
        key_source = "credential_encryption_key"
    elif active_count == 0:
        status = "unused"
        reason = "no_credentials_stored"
        key_source = None
    elif placeholder_secret:
        status = "not_ready"
        reason = "credential_encryption_key_missing"
        key_source = None
    else:
        status = "warning"
        reason = "using_secret_key_fallback"
        key_source = "secret_key_fallback"
    return {
        "profile": "webarchiver-credential-encryption-status-v1",
        "status": status,
        "reason": reason,
        "active_credential_count": active_count,
        "key_source": key_source,
        "explicit_key_configured": explicit_key is not None,
    }


def _configured(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None
