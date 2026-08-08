from __future__ import annotations

import re

_SENSITIVE_CONFIG_FIELDS = {"secret_key"}
_SECRET_VALUE_PATTERN = re.compile(
    "(" + "sk" + r"-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})"
)


def _sanitize_public_payload(value: object) -> object:
    if isinstance(value, dict):
        return {
            str(key): _sanitize_public_payload(item)
            for key, item in value.items()
            if not _is_sensitive_payload_key(str(key))
        }
    if isinstance(value, list):
        return [_sanitize_public_payload(item) for item in value]
    if isinstance(value, str):
        return _redact_secret_values(value)
    return value


def _is_sensitive_payload_key(key: str) -> bool:
    key_lower = key.lower()
    if key_lower in {"api_key_configured", "api_key_source"}:
        return False
    return key_lower in {
        "api_key",
        "secret",
        "token",
        "password",
        "worker_id",
        "worker_identity",
        "claimed_by",
    } or key_lower.endswith("_token")


def _redact_secret_values(text: str) -> str:
    return _SECRET_VALUE_PATTERN.sub("[REDACTED]", text)


def _public_settings_payload(settings: object) -> dict[str, object]:
    payload = settings.model_dump()
    return {
        key: "[REDACTED]"
        if value is not None and (key in _SENSITIVE_CONFIG_FIELDS or key.endswith("database_url"))
        else value
        for key, value in payload.items()
    }


def _close_session(session: object | None) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        close()


def _commit_session(session: object | None) -> None:
    commit = getattr(session, "commit", None)
    if callable(commit):
        commit()


def _rollback_session(session: object | None) -> None:
    rollback = getattr(session, "rollback", None)
    if callable(rollback):
        rollback()


__all__ = [
    "_close_session",
    "_commit_session",
    "_public_settings_payload",
    "_redact_secret_values",
    "_rollback_session",
    "_sanitize_public_payload",
]
