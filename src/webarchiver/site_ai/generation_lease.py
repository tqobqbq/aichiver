from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
from uuid import uuid4

from webarchiver.db.models import ApexDomain
from webarchiver.time import unix_seconds


GENERATION_LEASE_TTL = timedelta(hours=24)
GENERATION_LEASE_NOTE_KEY = "site_ai_generation_lease"
_LEASE_PROFILE = "site-ai-generation-lease-v1"
_OPERATIONS = frozenset({"generate", "rewrite"})


class GenerationLeaseConflict(RuntimeError):
    """A generation result no longer owns its durable apex reservation."""

    failure_kind = "conflict"


@dataclass(frozen=True, slots=True)
class GenerationLease:
    apex_domain_id: int
    token: str
    operation: str
    package_id: int | None
    subject_version: str
    started_at: datetime
    expires_at: datetime


def generation_subject_version(payload: Mapping[str, object]) -> str:
    encoded = json.dumps(
        dict(payload),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def reserve_generation_lease(
    apex: ApexDomain,
    *,
    operation: str,
    subject_version: str,
    now: datetime,
    package_id: int | None = None,
) -> GenerationLease | None:
    instant = _utc(now).replace(microsecond=0)
    current = current_generation_lease(apex)
    if current is not None and current.expires_at > instant:
        return None
    normalized_operation = str(operation).strip().lower()
    if normalized_operation not in _OPERATIONS:
        raise ValueError("invalid generation lease operation")
    normalized_package_id = _package_id(normalized_operation, package_id)
    normalized_subject = _subject_version(subject_version)
    lease = GenerationLease(
        apex_domain_id=int(apex.id),
        token=uuid4().hex,
        operation=normalized_operation,
        package_id=normalized_package_id,
        subject_version=normalized_subject,
        started_at=instant,
        expires_at=instant + GENERATION_LEASE_TTL,
    )
    notes = dict(apex.notes_json or {})
    notes[GENERATION_LEASE_NOTE_KEY] = _lease_payload(lease)
    apex.notes_json = notes
    return lease


def require_generation_lease(
    apex: ApexDomain,
    lease: GenerationLease,
    *,
    subject_version: str,
    now: datetime,
) -> None:
    current = current_generation_lease(apex)
    if (
        current is None
        or not _same_owner(current, lease)
        or current.expires_at <= _utc(now)
        or current.subject_version != lease.subject_version
        or current.subject_version != _subject_version(subject_version)
    ):
        raise GenerationLeaseConflict(
            f"site AI {lease.operation} lease was replaced, expired, or changed"
        )


def release_generation_lease(
    apex: ApexDomain,
    lease: GenerationLease,
) -> bool:
    current = current_generation_lease(apex)
    if current is None or not _same_owner(current, lease):
        return False
    notes = dict(apex.notes_json or {})
    notes.pop(GENERATION_LEASE_NOTE_KEY, None)
    apex.notes_json = notes
    return True


def current_generation_lease(apex: ApexDomain) -> GenerationLease | None:
    notes = apex.notes_json if isinstance(apex.notes_json, Mapping) else {}
    raw = notes.get(GENERATION_LEASE_NOTE_KEY)
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or raw.get("profile") != _LEASE_PROFILE:
        raise GenerationLeaseConflict("site AI generation lease state is malformed")
    try:
        operation = str(raw["operation"])
        token = str(raw["token"])
        subject_version = _subject_version(str(raw["subject_version"]))
        apex_domain_id = int(raw["apex_domain_id"])
        started_at = _parse_instant(raw["started_at"])
        expires_at = _parse_instant(raw["expires_at"])
        package_id = _package_id(operation, raw.get("package_id"))
    except (KeyError, TypeError, ValueError) as exc:
        raise GenerationLeaseConflict(
            "site AI generation lease state is malformed"
        ) from exc
    if (
        operation not in _OPERATIONS
        or not token
        or len(token) > 128
        or apex_domain_id != int(apex.id)
        or expires_at <= started_at
    ):
        raise GenerationLeaseConflict("site AI generation lease state is malformed")
    return GenerationLease(
        apex_domain_id=apex_domain_id,
        token=token,
        operation=operation,
        package_id=package_id,
        subject_version=subject_version,
        started_at=started_at,
        expires_at=expires_at,
    )


def _lease_payload(lease: GenerationLease) -> dict[str, object]:
    return {
        "profile": _LEASE_PROFILE,
        "apex_domain_id": lease.apex_domain_id,
        "token": lease.token,
        "operation": lease.operation,
        "package_id": lease.package_id,
        "subject_version": lease.subject_version,
        "started_at": unix_seconds(lease.started_at),
        "expires_at": unix_seconds(lease.expires_at),
    }


def _same_owner(left: GenerationLease, right: GenerationLease) -> bool:
    return (
        left.apex_domain_id,
        left.token,
        left.operation,
        left.package_id,
    ) == (
        right.apex_domain_id,
        right.token,
        right.operation,
        right.package_id,
    )


def _subject_version(value: str) -> str:
    normalized = str(value).strip().lower()
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        raise ValueError("generation lease subject_version must be a SHA-256 digest")
    return normalized


def _package_id(operation: str, value: object) -> int | None:
    if operation == "generate":
        if value is not None:
            raise ValueError("generate lease cannot have a package_id")
        return None
    if isinstance(value, bool):
        raise ValueError("rewrite lease package_id must be positive")
    parsed = int(value)
    if parsed <= 0:
        raise ValueError("rewrite lease package_id must be positive")
    return parsed


def _parse_instant(value: object) -> datetime:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("generation lease timestamp must be an integer Unix second")
    try:
        return datetime.fromtimestamp(value, tz=UTC)
    except (OSError, OverflowError, ValueError) as exc:
        raise ValueError("generation lease timestamp is out of range") from exc


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


__all__ = [
    "GENERATION_LEASE_NOTE_KEY",
    "GENERATION_LEASE_TTL",
    "GenerationLease",
    "GenerationLeaseConflict",
    "current_generation_lease",
    "generation_subject_version",
    "release_generation_lease",
    "require_generation_lease",
    "reserve_generation_lease",
]
