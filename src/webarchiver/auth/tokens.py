from __future__ import annotations

from datetime import UTC, datetime, timedelta

from webarchiver.security import generate_token, hash_token


def issue_token(ttl_seconds: int, prefix: str = "wa") -> tuple[str, str, datetime]:
    raw = generate_token(prefix=prefix)
    expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)
    return raw, hash_token(raw), expires_at
