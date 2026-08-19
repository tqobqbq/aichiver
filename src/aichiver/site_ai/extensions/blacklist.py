"""Persistent URL-blacklist adapter used by trusted package contexts."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from aichiver.db.models import UrlBlacklistRule
from aichiver.integer_limits import validate_signed_int32
from aichiver.url_identity import canonical_wire_url

BLACKLIST_RULE_KINDS = frozenset({"exact", "host", "path_prefix", "glob"})
MAX_BLACKLIST_PATTERN_BYTES = 16_384


class BlacklistRuleError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class BlacklistRule:
    id: int
    kind: str
    pattern: str
    enabled: bool

    def __post_init__(self) -> None:
        validate_signed_int32(self.id, label="blacklist rule id")
        if self.kind not in BLACKLIST_RULE_KINDS:
            raise BlacklistRuleError("unsupported blacklist rule kind")
        _rule_text(self.pattern)
        if type(self.enabled) is not bool:
            raise TypeError("blacklist rule enabled must be a boolean")


class DirectUrlBlacklist:
    """Read and mutate project-local blacklist rules in the root transaction."""

    def __init__(self, session: Session) -> None:
        if not isinstance(session, Session):
            raise TypeError("blacklist adapter requires a SQLAlchemy Session")
        self._session = session

    def matches(self, url: str) -> bool:
        canonical = canonical_wire_url(url)
        rules = self._session.execute(
            select(
                UrlBlacklistRule.id,
                UrlBlacklistRule.kind,
                UrlBlacklistRule.pattern,
                UrlBlacklistRule.enabled,
            )
            .where(UrlBlacklistRule.enabled.is_(True))
            .order_by(UrlBlacklistRule.id.asc())
        ).all()
        # The SELECT result is the policy snapshot for this route decision.
        return any(
            blacklist_rule_matches(
                kind=str(row.kind),
                pattern=str(row.pattern),
                canonical_url=canonical,
            )
            for row in rules
        )

    def list(self) -> list[BlacklistRule]:
        rows = self._session.execute(
            select(
                UrlBlacklistRule.id,
                UrlBlacklistRule.kind,
                UrlBlacklistRule.pattern,
                UrlBlacklistRule.enabled,
            ).order_by(UrlBlacklistRule.id.asc())
        ).all()
        return [
            BlacklistRule(
                id=int(row.id),
                kind=str(row.kind),
                pattern=str(row.pattern),
                enabled=bool(row.enabled),
            )
            for row in rows
        ]

    def add(self, *, kind: str, pattern: str) -> BlacklistRule:
        normalized_kind = _rule_kind(kind)
        normalized_pattern = normalize_blacklist_pattern(
            normalized_kind,
            pattern,
        )
        row = UrlBlacklistRule(
            kind=normalized_kind,
            pattern=normalized_pattern,
            enabled=True,
        )
        self._session.add(row)
        self._session.flush()
        return BlacklistRule(
            id=int(row.id),
            kind=str(row.kind),
            pattern=str(row.pattern),
            enabled=bool(row.enabled),
        )

    def remove(self, rule_id: int) -> bool:
        try:
            normalized_id = validate_signed_int32(
                rule_id,
                label="blacklist rule id",
            )
        except (TypeError, ValueError) as exc:
            raise BlacklistRuleError(
                "blacklist rule id is not a PostgreSQL INTEGER"
            ) from exc
        result = self._session.execute(
            delete(UrlBlacklistRule).where(UrlBlacklistRule.id == normalized_id)
        )
        return result.rowcount == 1


def normalize_blacklist_pattern(kind: str, pattern: str) -> str:
    normalized_kind = _rule_kind(kind)
    raw = _rule_text(pattern)
    if normalized_kind == "exact":
        try:
            normalized = canonical_wire_url(raw)
        except (TypeError, ValueError) as exc:
            raise BlacklistRuleError("exact pattern is not a valid URL") from exc
    elif normalized_kind == "host":
        if any(marker in raw for marker in ("://", "/", "?", "#", "@")):
            raise BlacklistRuleError("host pattern must contain only a hostname")
        normalized = _normalize_host_pattern(raw)
    elif normalized_kind == "path_prefix":
        raw_parts = urlsplit(raw)
        if raw_parts.query or raw_parts.fragment:
            raise BlacklistRuleError(
                "path_prefix pattern must not contain query or fragment text"
            )
        try:
            normalized = canonical_wire_url(raw)
        except (TypeError, ValueError) as exc:
            raise BlacklistRuleError("path_prefix pattern is not a valid URL") from exc
    else:
        normalized = _normalize_glob_pattern(raw)
    return _rule_text(normalized)


def blacklist_rule_matches(
    *,
    kind: str,
    pattern: str,
    canonical_url: str,
) -> bool:
    normalized_kind = _rule_kind(kind)
    canonical = canonical_wire_url(canonical_url)
    normalized_pattern = normalize_blacklist_pattern(normalized_kind, pattern)
    if normalized_kind == "exact":
        return canonical == normalized_pattern
    if normalized_kind == "host":
        hostname = urlsplit(canonical).hostname or ""
        return hostname == normalized_pattern or hostname.endswith(
            f".{normalized_pattern}"
        )
    if normalized_kind == "path_prefix":
        target = urlsplit(canonical)
        prefix = urlsplit(normalized_pattern)
        return (
            target.scheme == prefix.scheme
            and target.netloc == prefix.netloc
            and target.path.startswith(prefix.path)
        )
    target = urlsplit(canonical)
    glob = urlsplit(normalized_pattern)
    return (
        target.scheme == glob.scheme
        and _star_matches(glob.netloc, target.netloc)
        and _star_matches(glob.path, target.path)
        and (not glob.query or _star_matches(glob.query, target.query))
    )


def _rule_kind(value: object) -> str:
    if not isinstance(value, str) or value not in BLACKLIST_RULE_KINDS:
        raise BlacklistRuleError("unsupported blacklist rule kind")
    return value


def _normalize_host_pattern(raw: str) -> str:
    address_text = raw[1:-1] if raw.startswith("[") and raw.endswith("]") else raw
    try:
        address = ipaddress.ip_address(address_text)
    except ValueError:
        pass
    else:
        if "%" in address_text:
            raise BlacklistRuleError("host pattern must not contain an IPv6 zone")
        return address.compressed

    raw_authority = urlsplit(f"//{raw}")
    raw_hostname = raw_authority.hostname
    expected_raw_authority = (
        f"[{raw_hostname}]"
        if raw_hostname is not None and ":" in raw_hostname
        else raw_hostname
    )
    if (
        raw_hostname is None
        or expected_raw_authority is None
        or raw_authority.netloc.casefold() != expected_raw_authority.casefold()
    ):
        raise BlacklistRuleError("host pattern must not include a port")

    try:
        canonical = canonical_wire_url(f"https://{raw}/")
    except (TypeError, ValueError) as exc:
        raise BlacklistRuleError("host pattern is invalid") from exc
    parts = urlsplit(canonical)
    hostname = parts.hostname
    expected_authority = (
        f"[{hostname}]" if hostname is not None and ":" in hostname else hostname
    )
    if hostname is None or parts.netloc != expected_authority:
        raise BlacklistRuleError("host pattern must not include a port")
    return hostname


def _normalize_glob_pattern(raw: str) -> str:
    scheme, separator, _remainder = raw.partition("://")
    if separator != "://" or scheme.casefold() not in {"http", "https"}:
        raise BlacklistRuleError("glob pattern must start with http:// or https://")
    try:
        parts = urlsplit(raw)
        hostname = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise BlacklistRuleError("glob pattern is not a valid URL pattern") from exc
    if parts.fragment:
        raise BlacklistRuleError("glob pattern must not contain a fragment")
    if hostname is None or parts.username is not None or parts.password is not None:
        raise BlacklistRuleError("glob pattern is not a valid URL pattern")

    labels = hostname.split(".")
    wildcard_labels = {index for index, label in enumerate(labels) if "*" in label}
    if not wildcard_labels:
        try:
            return canonical_wire_url(raw)
        except (TypeError, ValueError) as exc:
            raise BlacklistRuleError("glob pattern is not a valid URL pattern") from exc

    protected_labels: list[str] = []
    for index, label in enumerate(labels):
        if index not in wildcard_labels:
            protected_labels.append(label)
            continue
        try:
            label.encode("ascii")
        except UnicodeEncodeError as exc:
            raise BlacklistRuleError(
                "wildcard hostname labels must use ASCII literals"
            ) from exc
        protected_labels.append(label.replace("*", "a"))

    protected_host = ".".join(protected_labels)
    protected_authority = protected_host
    if port is not None:
        protected_authority = f"{protected_authority}:{port}"
    protected = urlunsplit(
        (
            parts.scheme,
            protected_authority,
            parts.path,
            parts.query,
            "",
        )
    )
    try:
        canonical = canonical_wire_url(protected)
    except (TypeError, ValueError) as exc:
        raise BlacklistRuleError("glob pattern is not a valid URL pattern") from exc
    canonical_parts = urlsplit(canonical)
    canonical_hostname = canonical_parts.hostname
    if canonical_hostname is None:
        raise BlacklistRuleError("glob wildcard normalization failed")
    canonical_labels = canonical_hostname.split(".")
    if len(canonical_labels) != len(labels):
        raise BlacklistRuleError("glob wildcard normalization failed")
    for index in wildcard_labels:
        canonical_labels[index] = labels[index].casefold()
    normalized_host = ".".join(canonical_labels)
    normalized_authority = normalized_host
    if canonical_parts.port is not None:
        normalized_authority = f"{normalized_authority}:{canonical_parts.port}"
    return urlunsplit(
        (
            canonical_parts.scheme,
            normalized_authority,
            canonical_parts.path,
            canonical_parts.query,
            "",
        )
    )


def _star_matches(pattern: str, value: str) -> bool:
    expression = re.escape(pattern).replace(r"\*", ".*")
    return re.fullmatch(expression, value, flags=re.DOTALL) is not None


def _rule_text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("blacklist rule pattern must be text")
    if not value:
        raise BlacklistRuleError("blacklist rule pattern must not be empty")
    if len(value.encode("utf-8")) > MAX_BLACKLIST_PATTERN_BYTES:
        raise BlacklistRuleError(
            f"blacklist rule pattern exceeds {MAX_BLACKLIST_PATTERN_BYTES} bytes"
        )
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise BlacklistRuleError(
            "blacklist rule pattern must not contain control characters"
        )
    return value


__all__ = [
    "BLACKLIST_RULE_KINDS",
    "BlacklistRule",
    "BlacklistRuleError",
    "DirectUrlBlacklist",
    "MAX_BLACKLIST_PATTERN_BYTES",
    "blacklist_rule_matches",
    "normalize_blacklist_pattern",
]
