"""Strict, site-neutral locators returned by a candidate ``trial`` hook.

The manifest is navigation, not evidence.  It lets a trusted observer find a
small set of candidate-authored rows while the rollback-only transaction is
still open.  The observer independently reads the rows and verifies their
meaning against host-owned network, helper, artifact, and target evidence.

Only table names, complete row keys, column roles, and supplied-entry indexes
belong here.  Statuses, expected values, URLs, SQL, predicates, digests, MIME
types, timestamps, and assertions do not.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import re

TRIAL_EVIDENCE_MANIFEST_VERSION = 1
TRIAL_EVIDENCE_MANIFEST_MAX_BYTES = 32 * 1024
TRIAL_EVIDENCE_MANIFEST_MAX_ITEMS = 16
TRIAL_EVIDENCE_MANIFEST_MAX_ROWS_PER_ITEM = 16
TRIAL_EVIDENCE_MANIFEST_MAX_KEY_COLUMNS = 4
TRIAL_EVIDENCE_MANIFEST_MAX_TEXT_FIELDS = 16
TRIAL_EVIDENCE_MANIFEST_MAX_MEDIA_PER_ITEM = 32
TRIAL_EVIDENCE_MANIFEST_MAX_LINKS_PER_ITEM = 32

_IDENTIFIER_RE = re.compile(r"[a-z][a-z0-9_]{0,62}\Z")
_ALIAS_RE = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
_KEY_STRING_MAX_BYTES = 512
_KEY_INTEGER_MIN = -(2**63)
_KEY_INTEGER_MAX = 2**63 - 1
_CAPTURE_KINDS = frozenset({"get", "post"})


class TrialEvidenceManifestError(ValueError):
    """A trial result is not a safe locator manifest."""


@dataclass(frozen=True, slots=True)
class RowLocator:
    table: str
    key: tuple[tuple[str, int | str], ...]


@dataclass(frozen=True, slots=True)
class FieldLocator:
    row: str
    column: str


@dataclass(frozen=True, slots=True)
class CaptureLocator:
    kind: str
    identifier: FieldLocator


@dataclass(frozen=True, slots=True)
class MediaLocator:
    row: str
    url: FieldLocator
    artifact: FieldLocator
    capture: CaptureLocator
    observed: FieldLocator


@dataclass(frozen=True, slots=True)
class LinkLocator:
    left: FieldLocator
    right: FieldLocator


@dataclass(frozen=True, slots=True)
class TrialEvidenceItem:
    entry: int
    rows: tuple[tuple[str, RowLocator], ...]
    source: FieldLocator
    owner: FieldLocator | None
    observed: FieldLocator
    text: tuple[FieldLocator, ...]
    media: tuple[MediaLocator, ...]
    links: tuple[LinkLocator, ...]
    plan: FieldLocator | None

    def row(self, alias: str) -> RowLocator:
        for name, locator in self.rows:
            if name == alias:
                return locator
        raise KeyError(alias)


@dataclass(frozen=True, slots=True)
class TrialEvidenceManifest:
    version: int
    items: tuple[TrialEvidenceItem, ...]


def parse_trial_evidence_manifest(
    value: object,
    *,
    entry_count: int | None = None,
) -> TrialEvidenceManifest:
    """Parse an exact locator-only manifest and reject ambiguous input.

    ``entry_count`` is the number of entry URLs supplied by the host.  When it
    is provided, every supplied entry must have at least one locator item and
    no other entry index is accepted.
    """

    if entry_count is not None:
        if (
            type(entry_count) is not int
            or entry_count <= 0
            or entry_count > TRIAL_EVIDENCE_MANIFEST_MAX_ITEMS
        ):
            raise TrialEvidenceManifestError("entry count is invalid")
    root = _mapping(value, label="manifest")
    _exact_keys(root, {"v", "items"}, label="manifest")
    if root["v"] != TRIAL_EVIDENCE_MANIFEST_VERSION or type(root["v"]) is not int:
        raise TrialEvidenceManifestError("manifest version is unsupported")
    _bounded_wire_size(root)
    raw_items = _sequence(root["items"], label="manifest items")
    if not raw_items or len(raw_items) > TRIAL_EVIDENCE_MANIFEST_MAX_ITEMS:
        raise TrialEvidenceManifestError("manifest item count is invalid")
    items = tuple(_parse_item(item, entry_count=entry_count) for item in raw_items)
    item_identities = tuple(
        (
            item.entry,
            tuple(sorted((row.table, row.key) for _alias_name, row in item.rows)),
        )
        for item in items
    )
    if len(set(item_identities)) != len(item_identities):
        raise TrialEvidenceManifestError("manifest items must be unique")
    if entry_count is not None and {item.entry for item in items} != set(
        range(entry_count)
    ):
        raise TrialEvidenceManifestError("manifest does not cover every supplied entry")
    return TrialEvidenceManifest(
        version=TRIAL_EVIDENCE_MANIFEST_VERSION,
        items=items,
    )


def _parse_item(value: object, *, entry_count: int | None) -> TrialEvidenceItem:
    item = _mapping(value, label="manifest item")
    _exact_keys(
        item,
        {
            "entry",
            "rows",
            "source",
            "owner",
            "observed",
            "text",
            "media",
            "links",
            "plan",
        },
        label="manifest item",
    )
    entry = item["entry"]
    if type(entry) is not int or entry < 0:
        raise TrialEvidenceManifestError("manifest entry index is invalid")
    if entry_count is not None and entry >= entry_count:
        raise TrialEvidenceManifestError("manifest entry index is out of range")

    raw_rows = _mapping(item["rows"], label="manifest rows")
    if not raw_rows or len(raw_rows) > TRIAL_EVIDENCE_MANIFEST_MAX_ROWS_PER_ITEM:
        raise TrialEvidenceManifestError("manifest row count is invalid")
    rows: list[tuple[str, RowLocator]] = []
    for alias, raw_row in raw_rows.items():
        name = _alias(alias, label="row alias")
        row = _mapping(raw_row, label="row locator")
        _exact_keys(row, {"table", "key"}, label="row locator")
        table = _identifier(row["table"], label="table")
        raw_key = _mapping(row["key"], label="row key")
        if not raw_key or len(raw_key) > TRIAL_EVIDENCE_MANIFEST_MAX_KEY_COLUMNS:
            raise TrialEvidenceManifestError("row key column count is invalid")
        key = tuple(
            sorted(
                (
                    _identifier(column, label="key column"),
                    _key_value(key_value),
                )
                for column, key_value in raw_key.items()
            )
        )
        rows.append((name, RowLocator(table=table, key=key)))
    if len({row for _name, row in rows}) != len(rows):
        raise TrialEvidenceManifestError("row locators must be unique")
    row_aliases = frozenset(name for name, _locator in rows)

    source = _field(item["source"], rows=row_aliases, label="source")
    owner = _optional_field(item["owner"], rows=row_aliases, label="owner")
    observed = _field(item["observed"], rows=row_aliases, label="observed")

    raw_text = _sequence(item["text"], label="text locators")
    if len(raw_text) > TRIAL_EVIDENCE_MANIFEST_MAX_TEXT_FIELDS:
        raise TrialEvidenceManifestError("text locator count is invalid")
    text = tuple(
        _field(locator, rows=row_aliases, label="text") for locator in raw_text
    )
    _unique_fields(text, label="text")

    raw_media = _sequence(item["media"], label="media locators")
    if len(raw_media) > TRIAL_EVIDENCE_MANIFEST_MAX_MEDIA_PER_ITEM:
        raise TrialEvidenceManifestError("media locator count is invalid")
    media = tuple(_parse_media(locator, rows=row_aliases) for locator in raw_media)
    if len(set(media)) != len(media):
        raise TrialEvidenceManifestError("media locators must be unique")

    raw_links = _sequence(item["links"], label="link locators")
    if len(raw_links) > TRIAL_EVIDENCE_MANIFEST_MAX_LINKS_PER_ITEM:
        raise TrialEvidenceManifestError("link locator count is invalid")
    links = tuple(_parse_link(link, rows=row_aliases) for link in raw_links)
    if len({(link.left, link.right) for link in links}) != len(links):
        raise TrialEvidenceManifestError("link locators must be unique")

    plan = _optional_field(item["plan"], rows=row_aliases, label="plan")
    referenced_aliases = {
        source.row,
        observed.row,
        *(field.row for field in text),
        *(alias for media_item in media for alias in _media_aliases(media_item)),
        *(alias for link in links for alias in (link.left.row, link.right.row)),
    }
    if owner is not None:
        referenced_aliases.add(owner.row)
    if plan is not None:
        referenced_aliases.add(plan.row)
    if referenced_aliases != set(row_aliases):
        raise TrialEvidenceManifestError("every row locator must have a semantic role")

    return TrialEvidenceItem(
        entry=entry,
        rows=tuple(rows),
        source=source,
        owner=owner,
        observed=observed,
        text=text,
        media=media,
        links=links,
        plan=plan,
    )


def _parse_media(value: object, *, rows: frozenset[str]) -> MediaLocator:
    media = _mapping(value, label="media locator")
    _exact_keys(
        media,
        {"row", "url", "artifact", "capture", "observed"},
        label="media locator",
    )
    row = _alias(media["row"], label="media row")
    if row not in rows:
        raise TrialEvidenceManifestError("media row alias is unknown")
    capture = _mapping(media["capture"], label="capture locator")
    _exact_keys(capture, {"kind", "id"}, label="capture locator")
    kind = capture["kind"]
    if type(kind) is not str or kind not in _CAPTURE_KINDS:
        raise TrialEvidenceManifestError("capture kind is invalid")
    return MediaLocator(
        row=row,
        url=_field(media["url"], rows=rows, label="media URL"),
        artifact=_field(media["artifact"], rows=rows, label="media artifact"),
        capture=CaptureLocator(
            kind=kind,
            identifier=_field(capture["id"], rows=rows, label="capture identifier"),
        ),
        observed=_field(media["observed"], rows=rows, label="media observed time"),
    )


def _parse_link(value: object, *, rows: frozenset[str]) -> LinkLocator:
    pair = _sequence(value, label="link locator")
    if len(pair) != 2:
        raise TrialEvidenceManifestError("link locator must contain two fields")
    return LinkLocator(
        left=_field(pair[0], rows=rows, label="link left"),
        right=_field(pair[1], rows=rows, label="link right"),
    )


def _field(value: object, *, rows: frozenset[str], label: str) -> FieldLocator:
    pair = _sequence(value, label=f"{label} locator")
    if len(pair) != 2:
        raise TrialEvidenceManifestError(f"{label} locator must contain two names")
    row = _alias(pair[0], label=f"{label} row")
    if row not in rows:
        raise TrialEvidenceManifestError(f"{label} row alias is unknown")
    return FieldLocator(
        row=row,
        column=_identifier(pair[1], label=f"{label} column"),
    )


def _optional_field(
    value: object,
    *,
    rows: frozenset[str],
    label: str,
) -> FieldLocator | None:
    if value is None:
        return None
    return _field(value, rows=rows, label=label)


def _media_aliases(media: MediaLocator) -> tuple[str, ...]:
    return (
        media.row,
        media.url.row,
        media.artifact.row,
        media.capture.identifier.row,
        media.observed.row,
    )


def _unique_fields(fields: tuple[FieldLocator, ...], *, label: str) -> None:
    if len(set(fields)) != len(fields):
        raise TrialEvidenceManifestError(f"{label} locators must be unique")


def _mapping(value: object, *, label: str) -> Mapping[str, object]:
    if type(value) is not dict or not all(type(key) is str for key in value):
        raise TrialEvidenceManifestError(f"{label} must be an object")
    return value


def _sequence(value: object, *, label: str) -> Sequence[object]:
    if type(value) not in {list, tuple}:
        raise TrialEvidenceManifestError(f"{label} must be an array")
    return value


def _exact_keys(
    value: Mapping[str, object],
    expected: set[str],
    *,
    label: str,
) -> None:
    if set(value) != expected:
        raise TrialEvidenceManifestError(f"{label} fields are invalid")


def _identifier(value: object, *, label: str) -> str:
    if type(value) is not str or _IDENTIFIER_RE.fullmatch(value) is None:
        raise TrialEvidenceManifestError(f"{label} is invalid")
    return value


def _alias(value: object, *, label: str) -> str:
    if type(value) is not str or _ALIAS_RE.fullmatch(value) is None:
        raise TrialEvidenceManifestError(f"{label} is invalid")
    return value


def _key_value(value: object) -> int | str:
    if type(value) is int:
        if _KEY_INTEGER_MIN <= value <= _KEY_INTEGER_MAX:
            return value
        raise TrialEvidenceManifestError("row key integer is out of range")
    if type(value) is str:
        try:
            encoded = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise TrialEvidenceManifestError("row key string is invalid") from exc
        if (
            value
            and all(character.isprintable() for character in value)
            and len(encoded) <= _KEY_STRING_MAX_BYTES
        ):
            return value
    raise TrialEvidenceManifestError("row key value is invalid")


def _bounded_wire_size(value: Mapping[str, object]) -> None:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise TrialEvidenceManifestError("manifest is not canonical JSON") from exc
    if len(encoded) > TRIAL_EVIDENCE_MANIFEST_MAX_BYTES:
        raise TrialEvidenceManifestError("manifest is too large")


__all__ = [
    "CaptureLocator",
    "FieldLocator",
    "LinkLocator",
    "MediaLocator",
    "RowLocator",
    "TRIAL_EVIDENCE_MANIFEST_MAX_BYTES",
    "TRIAL_EVIDENCE_MANIFEST_MAX_ITEMS",
    "TRIAL_EVIDENCE_MANIFEST_VERSION",
    "TrialEvidenceItem",
    "TrialEvidenceManifest",
    "TrialEvidenceManifestError",
    "parse_trial_evidence_manifest",
]
