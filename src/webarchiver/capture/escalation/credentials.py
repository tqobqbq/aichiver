"""Credential readiness metadata for the optional login integration."""

from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexCredential
from webarchiver.settings import DEFAULT_SECRET_KEY, Settings, get_settings

_PLACEHOLDER_SECRET_KEYS = {
    DEFAULT_SECRET_KEY,
    "replace-with-at-least-32-random-characters",
}


def build_credential_encryption_status(
    db: Session,
    settings: Settings | None = None,
) -> dict[str, object]:
    settings = settings or get_settings()
    active_count = db.query(ApexCredential).count()
    explicit_key = _configured(settings.credential_encryption_key)
    secret_key = _configured(settings.secret_key)
    placeholder_secret = (
        secret_key in _PLACEHOLDER_SECRET_KEYS if secret_key is not None else True
    )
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
