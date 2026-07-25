from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from webarchiver.site_ai.record_identity import canonical_record_key


@dataclass(slots=True)
class HistoricalRecord:
    record: dict[str, Any]
    quality: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class KadoaIssue:
    kind: str
    record_key: str
    field: str | None = None
    expected: object = None
    observed: object = None

    def to_json(self) -> dict[str, object]:
        payload: dict[str, object] = {"kind": self.kind, "record_key": self.record_key}
        if self.field is not None:
            payload["field"] = self.field
        if self.expected is not None:
            payload["expected"] = self.expected
        if self.observed is not None:
            payload["observed"] = self.observed
        return payload


@dataclass(slots=True)
class KadoaGateResult:
    status: str
    checked_records: int
    issues: list[KadoaIssue] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        return self.status in {"accepted", "not_applicable"}

    def to_json(self) -> dict[str, object]:
        return {
            "status": self.status,
            "checked_records": self.checked_records,
            "issues": [issue.to_json() for issue in self.issues],
        }


def apply_schema_migration(record: dict[str, Any], migration: dict[str, Any] | None) -> dict[str, Any]:
    """Apply a declared old-record -> new-record schema migration.

    ``renamed`` maps old field names to new field names. ``removed`` drops old
    fields before comparison. ``added`` does not modify the old record; it only
    tells the diff gate not to penalize new-only fields. ``key_migration`` maps
    new identity key field names to old record field names so a declared key
    change participates in the same deterministic comparison.
    """
    out = dict(record)
    spec = migration if isinstance(migration, dict) else {}
    for old, new in _dict(spec.get("renamed")).items():
        if old in out:
            out[str(new)] = out.pop(old)
    for new, old in _dict(spec.get("key_migration")).items():
        new_field = str(new)
        old_field = str(old)
        if new_field not in out and old_field in record:
            out[new_field] = record[old_field]
    for field_name in _strings(spec.get("removed")):
        out.pop(field_name, None)
    return out


def validate_historical_acceptance(
    old_records: list[dict[str, Any] | HistoricalRecord],
    new_records: list[dict[str, Any] | HistoricalRecord],
    *,
    old_key_fields: list[str] | tuple[str, ...] | None = None,
    new_key_fields: list[str] | tuple[str, ...] | None = None,
    schema_migration: dict[str, Any] | None = None,
) -> KadoaGateResult:
    """Kadoa-style deterministic acceptance gate for a rewritten codec/package.

    The gate compares the candidate extraction against historical production
    records after applying any declared schema migration. It rejects unexplained
    coverage loss, changed comparable values, unstable identity, and residual
    quality regressions when both sides provide quality evidence.
    """
    old_entries = [_entry(item) for item in old_records]
    new_entries = [_entry(item) for item in new_records]
    if not old_entries:
        return KadoaGateResult("not_applicable", 0)
    migration = schema_migration if isinstance(schema_migration, dict) else {}
    old_keys = _key_fields(old_key_fields)
    new_keys = _key_fields(new_key_fields)
    issues: list[KadoaIssue] = []
    key_migration = _dict(migration.get("key_migration"))
    if old_keys != new_keys and not key_migration:
        issues.append(KadoaIssue("identity_key_changed_without_migration", "*", expected=old_keys, observed=new_keys))

    comparable_new = {_record_key(entry.record, new_keys): entry for entry in new_entries}
    added = set(_strings(migration.get("added")))
    for old in old_entries:
        migrated = apply_schema_migration(old.record, migration)
        key = _record_key(migrated, new_keys)
        legacy_key = _record_key(old.record, old_keys)
        label = key or legacy_key or "*"
        if not key:
            issues.append(KadoaIssue("identity_missing", label, expected=new_keys))
            continue
        new = comparable_new.get(key)
        if new is None:
            issues.append(KadoaIssue("historical_record_missing", label))
            continue
        _compare_record(migrated, new.record, key, added, issues)
        _compare_residual(old.quality, new.quality, key, issues)

    return KadoaGateResult("accepted" if not issues else "rejected", len(old_entries), issues)


def _compare_record(
    old: dict[str, Any],
    new: dict[str, Any],
    key: str,
    added: set[str],
    issues: list[KadoaIssue],
) -> None:
    comparable = sorted(field_name for field_name in old if _comparable_field(field_name))
    for field_name in comparable:
        old_value = old.get(field_name)
        new_value = new.get(field_name)
        if _is_empty(old_value):
            continue
        if _is_empty(new_value):
            issues.append(KadoaIssue("field_coverage_down", key, field=field_name, expected="non_empty", observed=new_value))
            continue
        if _canonical(old_value) != _canonical(new_value):
            issues.append(KadoaIssue("field_value_changed", key, field=field_name, expected=old_value, observed=new_value))
    for field_name in sorted(new):
        if (
            field_name not in old
            and field_name not in added
            and _comparable_field(field_name)
            and not _is_empty(new.get(field_name))
        ):
            issues.append(KadoaIssue("field_added_without_migration", key, field=field_name, observed=new.get(field_name)))


def _compare_residual(old_quality: dict[str, Any], new_quality: dict[str, Any], key: str, issues: list[KadoaIssue]) -> None:
    if not old_quality or not new_quality:
        return
    old_bytes = _number(old_quality.get("unexplained_bytes", old_quality.get("residual_bytes")))
    new_bytes = _number(new_quality.get("unexplained_bytes", new_quality.get("residual_bytes")))
    if old_bytes is not None and new_bytes is not None and new_bytes > old_bytes:
        issues.append(KadoaIssue("unexplained_residual_increased", key, expected=old_bytes, observed=new_bytes))


def _entry(item: dict[str, Any] | HistoricalRecord) -> HistoricalRecord:
    if isinstance(item, HistoricalRecord):
        return item
    if isinstance(item.get("record"), dict):
        return HistoricalRecord(dict(item["record"]), _quality_evidence(item))
    quality = _quality_evidence(item)
    record = {key: value for key, value in item.items() if key not in {"quality", "residual_breakdown", "_codec_quality"}}
    return HistoricalRecord(record, quality)


def _quality_evidence(item: dict[str, Any]) -> dict[str, Any]:
    quality = _dict(item.get("quality") or item.get("_codec_quality"))
    residual_breakdown = _dict(item.get("residual_breakdown"))
    if residual_breakdown:
        quality.update(residual_breakdown)
    return quality


def _key_fields(value: list[str] | tuple[str, ...] | None) -> list[str]:
    fields = _strings(value)
    return fields or ["source_url"]


def _record_key(record: dict[str, Any], fields: list[str]) -> str:
    try:
        return canonical_record_key(record, fields)
    except (TypeError, ValueError):
        return ""


def _dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _strings(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _comparable_field(field: str) -> bool:
    return not field.startswith("_") and field not in {"artifact_refs"}


def _is_empty(value: object) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _canonical(value: object) -> object:
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _canonical(value[key]) for key in sorted(value)}
    return value


def _number(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
