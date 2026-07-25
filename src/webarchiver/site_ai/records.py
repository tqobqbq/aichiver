from __future__ import annotations

import json
from dataclasses import dataclass
from html import escape
from typing import Any, Callable

from sqlalchemy import func, text, tuple_
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, SiteAiPackage, SiteAiRecordView
from webarchiver.db.session import fail_closed_savepoint
from webarchiver.site_ai.artifact_refs import (
    ArtifactReferenceIdentity,
    ArtifactReferenceLimitError,
    summarize_artifact_refs,
)
from webarchiver.site_ai.contracts import TemplateContract
from webarchiver.site_ai.record_identity import canonical_record_key
from webarchiver.site_ai.runtime_assertions import assert_record_view


STAGING_STAGE = "staging"
PRODUCTION_STAGE = "production"
DEFAULT_RECORD_VIEW_BATCH_MAX_ROWS = 256
DEFAULT_RECORD_VIEW_BATCH_MAX_BYTES = 1024 * 1024
DEFAULT_RECORD_VIEW_TOTAL_MAX_ROWS = 4096
DEFAULT_RECORD_VIEW_TOTAL_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_RECORD_VIEW_LIFECYCLE_MAX_ROWS = DEFAULT_RECORD_VIEW_TOTAL_MAX_ROWS
MAX_RECORD_VIEW_BIND_PARAMETERS = 32_768
_RECORD_INPUT_OVERHEAD_BYTES = 256
_RECORD_VIEW_OVERHEAD_BYTES = 128
_RECORD_VIEW_BINDS_PER_ROW = 12
_RECORD_VIEW_FIXED_BINDS = 1
_MAX_RECORD_JSON_DEPTH = 64
_ARTIFACT_REF_QUERY_ROWS = 256
_RECORD_VIEW_IDENTITY_FIELDS = (
    "site_package_id",
    "stage",
    "staging_run_id",
    "record_type",
    "record_key",
)


class RecordViewBatchLimitError(ValueError):
    """Record input or lifecycle work exceeds a configured hard bound."""


class RecordViewPersistenceError(RuntimeError):
    """The database cannot safely execute or prove a record-view bulk write."""


@dataclass(frozen=True, slots=True)
class RecordViewBatchLimits:
    max_rows: int = DEFAULT_RECORD_VIEW_BATCH_MAX_ROWS
    max_bytes: int = DEFAULT_RECORD_VIEW_BATCH_MAX_BYTES
    max_total_rows: int = DEFAULT_RECORD_VIEW_TOTAL_MAX_ROWS
    max_total_bytes: int = DEFAULT_RECORD_VIEW_TOTAL_MAX_BYTES
    max_bind_parameters: int = MAX_RECORD_VIEW_BIND_PARAMETERS

    def __post_init__(self) -> None:
        for name, value in (
            ("max_rows", self.max_rows),
            ("max_bytes", self.max_bytes),
            ("max_total_rows", self.max_total_rows),
            ("max_total_bytes", self.max_total_bytes),
            ("max_bind_parameters", self.max_bind_parameters),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"record view batch {name} must be a positive integer")
        if self.max_total_rows < self.max_rows:
            raise ValueError(
                "record view batch max_total_rows must be at least max_rows"
            )
        if self.max_total_bytes < self.max_bytes:
            raise ValueError(
                "record view batch max_total_bytes must be at least max_bytes"
            )
        if self.max_bind_parameters < (
            _RECORD_VIEW_FIXED_BINDS + _RECORD_VIEW_BINDS_PER_ROW
        ):
            raise ValueError(
                "record view bind parameter limit cannot hold one complete row"
            )
        if self.max_bind_parameters > MAX_RECORD_VIEW_BIND_PARAMETERS:
            raise ValueError(
                "record view bind parameter limit cannot exceed the platform hard limit"
            )


@dataclass(frozen=True, slots=True)
class _PreparedRecordView:
    identity: tuple[int, str, str, str, str]
    values: dict[str, object]
    estimated_bytes: int


def record_views_from_result(
    result: dict[str, object],
    *,
    url: str,
    limits: RecordViewBatchLimits = RecordViewBatchLimits(),
) -> list[dict[str, Any]]:
    """Copy only a bounded record payload out of script-private evidence."""

    if not isinstance(limits, RecordViewBatchLimits):
        raise TypeError("limits must be a RecordViewBatchLimits instance")
    candidates = result.get("saved_records")
    if isinstance(candidates, list):
        if len(candidates) > limits.max_total_rows:
            raise RecordViewBatchLimitError(
                "site_ai result exceeds the record input row limit: "
                f"record_count={len(candidates)}, "
                f"max_total_rows={limits.max_total_rows}"
            )
        source_records = [item for item in candidates if isinstance(item, dict)]
    else:
        record = result.get("record_view")
        source_records = [record] if isinstance(record, dict) else []
    # Bound the authored dictionaries before copying their hash tables into the
    # trusted validation seam.
    _assert_record_input_byte_bounds(source_records, limits=limits)
    records = [dict(record) for record in source_records]
    for record in records:
        record.setdefault("source_url", url)
    return records


def store_record_views(
    db: Session,
    *,
    package: SiteAiPackage,
    contract: TemplateContract,
    records: list[dict[str, Any]],
    stage: str,
    staging_run_id: str,
    script_id: int | None = None,
    limits: RecordViewBatchLimits = RecordViewBatchLimits(),
) -> list[SiteAiRecordView]:
    """Validate and upsert record views through bounded database statements.

    Duplicate durable identities are collapsed before SQL: the last input owns
    the stored values while the first occurrence fixes the stable return order.
    The function never commits or rolls back. Every validation and single-item
    size check completes before the first write; database failures propagate so
    the owning execution transaction can roll the whole batch back.
    """

    if not isinstance(limits, RecordViewBatchLimits):
        raise TypeError("limits must be a RecordViewBatchLimits instance")
    if not isinstance(staging_run_id, str):
        raise TypeError("staging_run_id must be a string")
    if len(records) > limits.max_total_rows:
        raise RecordViewBatchLimitError(
            "site_ai record views exceed the root transaction row limit (input): "
            f"record_count={len(records)}, max_total_rows={limits.max_total_rows}"
        )
    _assert_record_input_byte_bounds(records, limits=limits)
    normalized_stage = _stage(stage)
    package_id = _positive_id(getattr(package, "id", None), field="package.id")
    apex_domain_id = _positive_id(
        getattr(package, "apex_domain_id", None),
        field="package.apex_domain_id",
    )
    effective_script_id = (
        script_id if script_id is not None else getattr(package, "script_id", None)
    )
    if effective_script_id is not None:
        effective_script_id = _positive_id(effective_script_id, field="script_id")

    prepared_by_identity: dict[
        tuple[int, str, str, str, str],
        _PreparedRecordView,
    ] = {}
    artifact_ref_roots: list[object] = []
    input_estimated_bytes = 0
    for record in records:
        if not isinstance(record, dict):
            raise TypeError("site_ai record view must be a dictionary")
        assert_record_view(record, contract)
        schema, payload = contract.resolve_record(record)
        artifact_ref_roots.append(payload.get("artifact_refs"))
        record_key = _record_key(payload, schema.key_fields)
        source_url = str(
            payload.get(contract.record_identity.source_url_field)
            or record.get(contract.record_identity.source_url_field)
            or record.get("source_url")
            or ""
        ).strip()
        values: dict[str, object] = {
            "apex_domain_id": apex_domain_id,
            "site_package_id": package_id,
            "script_id": effective_script_id,
            "source_url": source_url,
            "record_key": record_key,
            "record_type": str(schema.record_type),
            "stage": normalized_stage,
            "staging_run_id": str(staging_run_id),
            "record_json": _record_json(record),
            "artifact_refs_json": _artifact_refs(payload),
            "is_deleted": False,
            "deleted_at": None,
        }
        identity = _record_view_identity(values)
        remaining_prepared_bytes = limits.max_total_bytes - input_estimated_bytes
        estimate_limit = min(limits.max_bytes, max(0, remaining_prepared_bytes))
        prepared = _PreparedRecordView(
            identity=identity,
            values=values,
            estimated_bytes=_estimated_record_view_bytes(
                values,
                limit=estimate_limit,
            ),
        )
        if prepared.estimated_bytes > limits.max_bytes:
            raise RecordViewBatchLimitError(
                "site_ai record view exceeds the batch byte limit: "
                f"estimated_bytes={prepared.estimated_bytes}, max_bytes={limits.max_bytes}"
            )
        input_estimated_bytes += prepared.estimated_bytes
        if input_estimated_bytes > limits.max_total_bytes:
            raise RecordViewBatchLimitError(
                "site_ai record views exceed the root transaction byte limit (input): "
                f"estimated_bytes={input_estimated_bytes}, "
                f"max_total_bytes={limits.max_total_bytes}"
            )
        # Replacing an existing key preserves dict insertion order: first
        # occurrence orders the result, last occurrence owns persisted values.
        prepared_by_identity[identity] = prepared

    try:
        input_artifact_refs = summarize_artifact_refs(artifact_ref_roots)
    except ArtifactReferenceLimitError as exc:
        raise RecordViewBatchLimitError(str(exc)) from exc
    if input_artifact_refs.invalid_count:
        raise RecordViewPersistenceError(
            "site_ai record views contain invalid Artifact references: "
            f"invalid_reference_count={input_artifact_refs.invalid_count}"
        )
    ordered = list(prepared_by_identity.values())
    if not ordered:
        return []
    total_estimated_bytes = sum(item.estimated_bytes for item in ordered)
    if total_estimated_bytes > limits.max_total_bytes:
        raise RecordViewBatchLimitError(
            "site_ai record views exceed the root transaction byte limit: "
            f"estimated_bytes={total_estimated_bytes}, "
            f"max_total_bytes={limits.max_total_bytes}"
        )

    persisted_artifact_refs = summarize_artifact_refs(
        item.values["artifact_refs_json"] for item in ordered
    )
    _validate_artifact_references(db, persisted_artifact_refs.identities)
    insert_factory = _dialect_insert(db)
    rows_by_identity: dict[
        tuple[int, str, str, str, str],
        SiteAiRecordView,
    ] = {}
    with fail_closed_savepoint(db):
        for chunk in _bounded_record_view_chunks(ordered, limits=limits):
            statement = _record_view_upsert_statement(
                insert_factory,
                [item.values for item in chunk],
            )
            returned = db.scalars(
                statement,
                execution_options={"populate_existing": True},
            ).all()
            chunk_rows = {
                _record_view_identity_from_row(row): row
                for row in returned
            }
            expected = {item.identity for item in chunk}
            if set(chunk_rows) != expected:
                raise RecordViewPersistenceError(
                    "site_ai record view upsert did not return every requested identity"
                )
            rows_by_identity.update(chunk_rows)
    return [rows_by_identity[item.identity] for item in ordered]


def _validate_artifact_references(
    db: Session,
    identities: frozenset[ArtifactReferenceIdentity],
) -> None:
    """Lock and prove every JSON reference with bounded set queries."""

    resolved = _locked_artifact_reference_rows(db, identities)
    missing = len(identities) - len(resolved)
    if missing:
        raise RecordViewPersistenceError(
            "site_ai record views reference missing, inactive, ambiguous, or "
            f"mismatched Artifacts: invalid_reference_count={missing}"
        )


def _locked_artifact_reference_rows(
    db: Session,
    identities: frozenset[ArtifactReferenceIdentity],
) -> dict[ArtifactReferenceIdentity, Artifact]:
    """Resolve a bounded identity set to active, locked Artifact rows."""

    if not identities:
        return {}
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    if dialect == "sqlite":
        # SQLite ignores FOR UPDATE. A no-op DML statement acquires its writer
        # lock without changing an Artifact or triggering column handlers.
        db.execute(text("UPDATE artifacts SET id = id WHERE 0"))
    artifact_ids = sorted(
        {
            artifact_id
            for artifact_id, _location in identities
            if artifact_id is not None
        }
    )
    locations = sorted(
        {
            (location.file_id, location.offset, location.size_bytes)
            for _artifact_id, location in identities
            if location is not None
        }
    )
    rows: dict[int, Artifact] = {}
    for chunk in _chunks(artifact_ids, size=_ARTIFACT_REF_QUERY_ROWS):
        query = (
            db.query(Artifact)
            .filter(
                Artifact.is_deleted.is_(False),
                Artifact.id.in_(chunk),
            )
        )
        if dialect != "sqlite":
            query = query.with_for_update(read=True)
        for row in query.all():
            rows[int(row.id)] = row
    for chunk in _chunks(locations, size=_ARTIFACT_REF_QUERY_ROWS):
        query = (
            db.query(Artifact)
            .filter(
                Artifact.is_deleted.is_(False),
                tuple_(Artifact.file_id, Artifact.offset, Artifact.size_bytes).in_(
                    chunk
                ),
            )
            .limit(len(chunk) + 1)
        )
        if dialect != "sqlite":
            query = query.with_for_update(read=True)
        matched = query.all()
        if len(matched) > len(chunk):
            raise RecordViewPersistenceError(
                "site_ai Artifact pack coordinates are ambiguous"
            )
        rows.update((int(row.id), row) for row in matched)

    rows_by_location: dict[tuple[int, int, int], list[Artifact]] = {}
    for row in rows.values():
        location = (int(row.file_id), int(row.offset), int(row.size_bytes))
        rows_by_location.setdefault(location, []).append(row)
    resolved: dict[ArtifactReferenceIdentity, Artifact] = {}
    for artifact_id, location in identities:
        by_id = rows.get(artifact_id) if artifact_id is not None else None
        by_location = None
        if location is not None:
            matches = rows_by_location.get(
                (location.file_id, location.offset, location.size_bytes),
                [],
            )
            if len(matches) == 1:
                by_location = matches[0]
        if artifact_id is not None and by_id is None:
            continue
        if location is not None and by_location is None:
            continue
        if (
            by_id is not None
            and by_location is not None
            and int(by_id.id) != int(by_location.id)
        ):
            continue
        row = by_id or by_location
        if row is not None:
            resolved[(artifact_id, location)] = row
    return resolved


def _chunks(values: list[Any], *, size: int):
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _bounded_record_view_chunks(
    records: list[_PreparedRecordView],
    *,
    limits: RecordViewBatchLimits,
):
    chunk: list[_PreparedRecordView] = []
    chunk_bytes = 0
    for record in records:
        if chunk and (
            len(chunk) >= limits.max_rows
            or chunk_bytes + record.estimated_bytes > limits.max_bytes
            or (
                _RECORD_VIEW_FIXED_BINDS
                + (len(chunk) + 1) * _RECORD_VIEW_BINDS_PER_ROW
                > limits.max_bind_parameters
            )
        ):
            yield chunk
            chunk = []
            chunk_bytes = 0
        chunk.append(record)
        chunk_bytes += record.estimated_bytes
    if chunk:
        yield chunk


def _dialect_insert(db: Session) -> Callable:
    bind = db.get_bind()
    dialect = bind.dialect.name if bind is not None else ""
    if dialect == "postgresql":
        return postgresql_insert
    if dialect == "sqlite":
        return sqlite_insert
    raise RecordViewPersistenceError(
        f"site_ai record view upsert is unsupported for {dialect or 'unknown'}"
    )


def _record_view_upsert_statement(
    insert_factory: Callable,
    values: list[dict[str, object]],
):
    if not values:
        raise ValueError("site_ai record view upsert requires at least one row")
    statement = insert_factory(SiteAiRecordView).values(values)
    return statement.on_conflict_do_update(
        index_elements=list(_RECORD_VIEW_IDENTITY_FIELDS),
        index_where=SiteAiRecordView.is_deleted.is_(False),
        set_={
            "apex_domain_id": statement.excluded.apex_domain_id,
            "script_id": statement.excluded.script_id,
            "source_url": statement.excluded.source_url,
            "record_json": statement.excluded.record_json,
            "artifact_refs_json": statement.excluded.artifact_refs_json,
            "deleted_at": None,
            "updated_at": func.now(),
        },
    ).returning(SiteAiRecordView)


def _record_view_identity(
    values: dict[str, object],
) -> tuple[int, str, str, str, str]:
    return (
        int(values["site_package_id"]),
        str(values["stage"]),
        str(values["staging_run_id"]),
        str(values["record_type"]),
        str(values["record_key"]),
    )


def _record_view_identity_from_row(
    row: SiteAiRecordView,
) -> tuple[int, str, str, str, str]:
    return (
        int(row.site_package_id),
        str(row.stage),
        str(row.staging_run_id),
        str(row.record_type),
        str(row.record_key),
    )


def _estimated_record_view_bytes(
    values: dict[str, object],
    *,
    limit: int = DEFAULT_RECORD_VIEW_TOTAL_MAX_BYTES,
) -> int:
    """Bound a prepared SQL row without materializing its full JSON encoding."""

    return _bounded_json_estimate(
        values,
        limit=limit,
        overhead=_RECORD_VIEW_OVERHEAD_BYTES,
    )


def _estimated_record_input_bytes(
    record: dict[str, Any],
    *,
    limit: int = DEFAULT_RECORD_VIEW_TOTAL_MAX_BYTES,
) -> int:
    return _bounded_json_estimate(
        record,
        limit=limit,
        overhead=_RECORD_INPUT_OVERHEAD_BYTES,
    )


def _bounded_json_estimate(value: object, *, limit: int, overhead: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("record JSON byte limit must be a non-negative integer")
    if limit < overhead:
        return limit + 1
    payload_limit = limit - overhead
    payload_bytes = _bounded_json_bytes(value, limit=payload_limit)
    return limit + 1 if payload_bytes > payload_limit else payload_bytes + overhead


def _bounded_json_bytes(value: object, *, limit: int) -> int:
    """Count JSON bytes with bounded temporary chunks and early rejection."""

    def add(total: int, amount: int) -> int:
        return limit + 1 if total > limit - amount else total + amount

    def string_size(value: str) -> int:
        total = 2
        for offset in range(0, len(value), 4096):
            encoded = json.dumps(
                value[offset : offset + 4096],
                ensure_ascii=False,
            ).encode("utf-8")
            total = add(total, max(0, len(encoded) - 2))
            if total > limit:
                break
        return total

    def walk(item: object, ancestors: set[int], depth: int) -> int:
        if depth > _MAX_RECORD_JSON_DEPTH:
            raise ValueError(
                f"record views exceed the JSON nesting limit of {_MAX_RECORD_JSON_DEPTH}"
            )
        if item is None or isinstance(item, bool):
            return len(json.dumps(item))
        if isinstance(item, int):
            # ceil(bit_length * log10(2)) is a conservative decimal digit
            # bound and avoids constructing arbitrarily large integer strings.
            estimated_digits = max(
                1,
                (item.bit_length() * 30103 + 99_999) // 100_000,
            )
            if item < 0:
                estimated_digits += 1
            return limit + 1 if estimated_digits > limit else estimated_digits
        if isinstance(item, float):
            try:
                return len(json.dumps(item, allow_nan=False))
            except ValueError as exc:
                raise ValueError("record JSON numbers must be finite") from exc
        if isinstance(item, str):
            return string_size(item)
        if not isinstance(item, (dict, list, tuple)):
            raise TypeError("record views must contain only JSON-compatible values")
        identity = id(item)
        if identity in ancestors:
            raise ValueError("record views must not contain recursive values")
        ancestors.add(identity)
        try:
            total = 2
            if isinstance(item, dict):
                entries = item.items()
                for index, (key, child) in enumerate(entries):
                    if not isinstance(key, str):
                        raise TypeError("record view object keys must be strings")
                    if index:
                        total = add(total, 1)
                    total = add(total, string_size(key))
                    total = add(total, 1)
                    total = add(total, walk(child, ancestors, depth + 1))
                    if total > limit:
                        break
                return total
            for index, child in enumerate(item):
                if index:
                    total = add(total, 1)
                total = add(total, walk(child, ancestors, depth + 1))
                if total > limit:
                    break
            return total
        finally:
            ancestors.remove(identity)

    return walk(value, set(), 0)


def _assert_record_input_byte_bounds(
    records: list[dict[str, Any]],
    *,
    limits: RecordViewBatchLimits,
) -> None:
    total_bytes = 0
    for record in records:
        if not isinstance(record, dict):
            raise TypeError("site_ai record view must be a dictionary")
        remaining_total = limits.max_total_bytes - total_bytes
        estimate_limit = min(limits.max_bytes, max(0, remaining_total))
        estimated_bytes = _estimated_record_input_bytes(
            record,
            limit=estimate_limit,
        )
        if estimated_bytes > remaining_total and remaining_total < limits.max_bytes:
            raise RecordViewBatchLimitError(
                "site_ai record views exceed the root transaction byte limit: "
                f"estimated_bytes>{limits.max_total_bytes}, "
                f"max_total_bytes={limits.max_total_bytes}"
            )
        if estimated_bytes > limits.max_bytes:
            raise RecordViewBatchLimitError(
                "site_ai record view exceeds the batch byte limit: "
                f"estimated_bytes={estimated_bytes}, max_bytes={limits.max_bytes}"
            )
        total_bytes += estimated_bytes
        if total_bytes > limits.max_total_bytes:
            raise RecordViewBatchLimitError(
                "site_ai record views exceed the root transaction byte limit: "
                f"estimated_bytes={total_bytes}, "
                f"max_total_bytes={limits.max_total_bytes}"
            )


def _positive_id(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def clear_staging_records(
    db: Session,
    *,
    package: SiteAiPackage,
    max_rows: int = DEFAULT_RECORD_VIEW_LIFECYCLE_MAX_ROWS,
) -> int:
    """Soft-delete a bounded staging set with one caller-owned UPDATE."""

    package_id = _positive_id(getattr(package, "id", None), field="package.id")
    _positive_limit(max_rows, field="max_rows")
    query = db.query(SiteAiRecordView).filter(
        SiteAiRecordView.site_package_id == package_id,
        SiteAiRecordView.stage == STAGING_STAGE,
        SiteAiRecordView.is_deleted.is_(False),
    )
    expected = _bounded_query_count(query, max_rows=max_rows, operation="clear staging")
    if expected == 0:
        return 0
    with fail_closed_savepoint(db):
        updated = query.update(
            {
                SiteAiRecordView.is_deleted: True,
                SiteAiRecordView.deleted_at: func.now(),
                SiteAiRecordView.updated_at: func.now(),
            },
            synchronize_session="fetch",
        )
        if updated != expected:
            raise RecordViewPersistenceError(
                "site_ai clear staging did not match its preflight row set"
            )
    return int(updated)


def promote_staging_records(
    db: Session,
    *,
    package: SiteAiPackage,
    max_rows: int = DEFAULT_RECORD_VIEW_LIFECYCLE_MAX_ROWS,
) -> int:
    """Promote one bounded record set using two dependency-ordered UPDATEs."""

    package_id = _positive_id(getattr(package, "id", None), field="package.id")
    staging_run_id = _required_staging_run_id(package)
    _positive_limit(max_rows, field="max_rows")
    production = db.query(SiteAiRecordView).filter(
        SiteAiRecordView.site_package_id == package_id,
        SiteAiRecordView.stage == PRODUCTION_STAGE,
        SiteAiRecordView.is_deleted.is_(False),
    )
    staging = db.query(SiteAiRecordView).filter(
        SiteAiRecordView.site_package_id == package_id,
        SiteAiRecordView.stage == STAGING_STAGE,
        SiteAiRecordView.staging_run_id == staging_run_id,
        SiteAiRecordView.is_deleted.is_(False),
    )
    production_count = _bounded_query_count(
        production,
        max_rows=max_rows,
        operation="retire production",
    )
    staging_count = _bounded_query_count(
        staging,
        max_rows=max_rows,
        operation="promote staging",
    )
    if staging_count == 0:
        return 0
    if production_count + staging_count > max_rows:
        raise RecordViewBatchLimitError(
            "site_ai record promotion exceeds the lifecycle transaction row limit: "
            f"record_count={production_count + staging_count}, max_rows={max_rows}"
        )
    # Keep this relation transition atomic even if an authored caller catches
    # the exception and later commits its outer transaction.
    with fail_closed_savepoint(db):
        if production_count:
            retired = production.update(
                {
                    SiteAiRecordView.is_deleted: True,
                    SiteAiRecordView.deleted_at: func.now(),
                    SiteAiRecordView.updated_at: func.now(),
                },
                synchronize_session="fetch",
            )
            if retired != production_count:
                raise RecordViewPersistenceError(
                    "site_ai production retirement did not match its preflight row set"
                )
        promoted = staging.update(
            {
                SiteAiRecordView.stage: PRODUCTION_STAGE,
                SiteAiRecordView.staging_run_id: "",
                SiteAiRecordView.updated_at: func.now(),
            },
            synchronize_session="fetch",
        )
        if promoted != staging_count:
            raise RecordViewPersistenceError(
                "site_ai staging promotion did not match its preflight row set"
            )
    return int(promoted)


def _required_staging_run_id(package: SiteAiPackage) -> str:
    value = getattr(package, "staging_run_id", None)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("package.staging_run_id must be a non-empty string")
    return value.strip()


def _positive_limit(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return value


def _bounded_query_count(query: Any, *, max_rows: int, operation: str) -> int:
    # Fetch only identities up to the rejection threshold.  A full COUNT would
    # scan every corrupt/legacy row precisely when this guard is meant to stop
    # abnormal work early.
    count = len(
        query.with_entities(SiteAiRecordView.id)
        .limit(max_rows + 1)
        .all()
    )
    if count > max_rows:
        raise RecordViewBatchLimitError(
            f"site_ai {operation} exceeds the lifecycle row limit: "
            f"record_count={count}, max_rows={max_rows}"
        )
    return count


def records_for_url(
    db: Session,
    *,
    apex_domain_id: int,
    url: str,
    stage: str = PRODUCTION_STAGE,
    max_rows: int = DEFAULT_RECORD_VIEW_TOTAL_MAX_ROWS,
) -> list[SiteAiRecordView]:
    _positive_limit(max_rows, field="max_rows")
    rows = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.apex_domain_id == apex_domain_id,
            SiteAiRecordView.source_url == url,
            SiteAiRecordView.stage == _stage(stage),
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiRecordView.id.asc())
        .limit(max_rows + 1)
        .all()
    )
    if len(rows) > max_rows:
        raise RecordViewBatchLimitError(
            "site_ai URL render exceeds the record row limit: "
            f"record_count>{max_rows}, max_rows={max_rows}"
        )
    return rows


def records_for_package(
    db: Session,
    *,
    package: SiteAiPackage,
    stage: str,
    limit: int = 25,
) -> list[SiteAiRecordView]:
    return (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == _stage(stage),
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiRecordView.id.asc())
        .limit(limit)
        .all()
    )


def render_records(
    records: list[dict[str, Any]],
    *,
    record_type: str,
    script_version: str | None = None,
    template_version: str | None = None,
) -> dict[str, object]:
    sections = [_render_record_html(record) for record in records]
    if not sections:
        sections = ["<p>No record_view is available for this URL.</p>"]
    return {
        "html": "<main>" + "".join(sections) + "</main>",
        "record_keys": [_display_record_key(record) for record in records],
        "record_type": record_type,
        "script_version": script_version,
        "template_version": template_version or "record.html",
        "warnings": [],
    }


def _record_key(
    record: dict[str, Any],
    key_fields: list[str],
) -> str:
    return canonical_record_key(record, key_fields)


def _artifact_refs(record: dict[str, Any]) -> dict[str, object] | None:
    refs = record.get("artifact_refs")
    if isinstance(refs, dict):
        return _jsonable(refs)
    if isinstance(refs, (list, tuple)):
        return {"items": json.loads(json.dumps(list(refs), ensure_ascii=False, default=str))}
    return None


def _stage(stage: str) -> str:
    text = str(stage or "").strip().lower()
    if text not in {STAGING_STAGE, PRODUCTION_STAGE}:
        raise ValueError("site_ai record stage must be staging or production")
    return text


def _jsonable(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    return json.loads(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def _record_json(record: dict[str, Any]) -> dict[str, Any]:
    return _jsonable({
        key: value
        for key, value in record.items()
        if not str(key).startswith("_") or key == "_codec_quality"
    })


def _render_record_html(record: dict[str, Any]) -> str:
    title = str(record.get("title") or record.get("record_key") or record.get("source_url") or "record_view")
    fields = []
    for key, value in record.items():
        if str(key).startswith("_"):
            continue
        if key in {"artifact_refs"}:
            continue
        fields.append(
            "<dt>"
            + escape(str(key))
            + "</dt><dd>"
            + _render_value(value)
            + "</dd>"
        )
    return (
        "<article data-record-key=\""
        + escape(_display_record_key(record), quote=True)
        + "\"><h1>"
        + escape(title)
        + "</h1><dl>"
        + "".join(fields)
        + "</dl></article>"
    )


def _render_value(value: object) -> str:
    if isinstance(value, str):
        return "<p>" + escape(value).replace("\n", "<br>") + "</p>"
    if isinstance(value, (int, float, bool)) or value is None:
        return "<p>" + escape(str(value)) + "</p>"
    return "<pre>" + escape(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)) + "</pre>"


def _display_record_key(record: dict[str, Any]) -> str:
    value = record.get("record_key") or record.get("source_url") or record.get("url") or ""
    return str(value)
