from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from webarchiver.db.identifiers import safe_sql_identifier


AllowedStructuredColumnType = Literal["text", "integer", "numeric", "boolean", "timestamp", "jsonb"]
GateMode = Literal["simulate", "trial", "public"]
PlacementMode = Literal["public_compat", "package_version"]

ALLOWED_COLUMN_TYPES: frozenset[str] = frozenset(
    {
        "text",
        "integer",
        "numeric",
        "boolean",
        "timestamp",
        "jsonb",
    }
)

ROW_METADATA_COLUMNS: dict[str, str] = {
    "_wa_source_url_id": "integer",
    "_wa_source_capture_kind": "text",
    "_wa_source_capture_id": "integer",
    "_wa_source_script_id": "integer",
    "_wa_source_script_version": "text",
    "_wa_table_schema_version": "text",
    "_wa_source_run_id": "text",
    "_wa_ingested_at": "timestamp",
    "_wa_lineage_json": "jsonb",
}


class StructuredTableSpecError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class StructuredColumnSpec:
    name: str
    column_type: str
    nullable: bool = True


@dataclass(frozen=True, slots=True)
class StructuredTableSpec:
    table_name: str
    owner_script_id: int
    owner_script_version: str
    schema_version: str
    columns: tuple[StructuredColumnSpec, ...]
    purpose: str = ""


@dataclass(frozen=True, slots=True)
class StructuredTableDdlSimulation:
    mode: str
    target_schema: str
    table_name: str
    qualified_table: str
    statements: tuple[str, ...]
    metadata_columns: dict[str, str]
    owner: dict[str, object]
    executes_ddl: bool = False


@dataclass(frozen=True, slots=True)
class StructuredTablePlacementContext:
    mode: PlacementMode = "public_compat"
    package_id: int | None = None
    package_version: int | None = None
    promoted_schema_name: str | None = None


@dataclass(frozen=True, slots=True)
class StructuredTablePlacementDecision:
    mode: str
    target_schema: str
    requires_package_binding: bool
    audit_evidence: dict[str, object]


@dataclass(frozen=True, slots=True)
class DdlGateContext:
    requested_mode: GateMode
    can_enable_real_ddl: bool
    trial_schema_name: str | None
    review_event_type: str | None
    reviewer: str | None = None
    placement: StructuredTablePlacementContext | None = None


@dataclass(frozen=True, slots=True)
class DdlGateDecision:
    allowed: bool
    action: str
    target_schema: str
    reason: str
    requires_public_gate: bool
    audit_event: dict[str, object]


def validate_structured_table_spec(spec: StructuredTableSpec) -> StructuredTableSpec:
    try:
        safe_sql_identifier(spec.table_name)
    except ValueError as exc:
        raise StructuredTableSpecError(str(exc)) from exc
    if spec.owner_script_id <= 0:
        raise StructuredTableSpecError("owner_script_id must be positive")
    if not spec.owner_script_version.strip():
        raise StructuredTableSpecError("owner_script_version is required")
    if not spec.schema_version.strip():
        raise StructuredTableSpecError("schema_version is required")
    if not spec.columns:
        raise StructuredTableSpecError("at least one structured column is required")

    seen: set[str] = set()
    for column in spec.columns:
        try:
            safe_sql_identifier(column.name)
        except ValueError as exc:
            raise StructuredTableSpecError(str(exc)) from exc
        if column.name in ROW_METADATA_COLUMNS:
            raise StructuredTableSpecError(f"reserved metadata column: {column.name}")
        if column.name in seen:
            raise StructuredTableSpecError(f"duplicate structured column: {column.name}")
        seen.add(column.name)
        if column.column_type not in ALLOWED_COLUMN_TYPES:
            raise StructuredTableSpecError(f"Unsupported structured column type: {column.column_type}")
    return spec


def simulate_structured_table_ddl(
    spec: StructuredTableSpec,
    *,
    target_schema: str = "public",
) -> StructuredTableDdlSimulation:
    spec = validate_structured_table_spec(spec)
    schema = _safe_schema(target_schema)
    table = safe_sql_identifier(spec.table_name)
    qualified_table = f"{schema}.{table}"
    column_sql = [_column_sql(column) for column in spec.columns]
    column_sql.extend(_metadata_column_sql())
    create_statement = f"CREATE TABLE IF NOT EXISTS {qualified_table} ({', '.join(column_sql)})"
    comment = (
        f"COMMENT ON TABLE {qualified_table} IS "
        f"'webarchiver structured table script_id={spec.owner_script_id} "
        f"script_version={_escape_comment(spec.owner_script_version)} "
        f"schema_version={_escape_comment(spec.schema_version)}'"
    )
    return StructuredTableDdlSimulation(
        mode="simulate",
        target_schema=schema,
        table_name=table,
        qualified_table=qualified_table,
        statements=(create_statement, comment),
        metadata_columns=dict(ROW_METADATA_COLUMNS),
        owner={
            "script_id": spec.owner_script_id,
            "script_version": spec.owner_script_version,
            "schema_version": spec.schema_version,
        },
    )


def resolve_structured_table_target_schema(
    spec: StructuredTableSpec,
    context: StructuredTablePlacementContext | None = None,
) -> StructuredTablePlacementDecision:
    validate_structured_table_spec(spec)
    placement = context or StructuredTablePlacementContext()
    if placement.mode == "public_compat":
        target_schema = "public"
        return StructuredTablePlacementDecision(
            mode=placement.mode,
            target_schema=target_schema,
            requires_package_binding=False,
            audit_evidence={
                "placement_mode": placement.mode,
                "target_schema": target_schema,
            },
        )

    if placement.mode != "package_version":
        raise StructuredTableSpecError(f"Unsupported structured table placement mode: {placement.mode}")
    if placement.package_id is None or placement.package_id <= 0:
        raise StructuredTableSpecError("package_id must be positive for package_version placement")
    if placement.package_version is None or placement.package_version <= 0:
        raise StructuredTableSpecError("package_version must be positive for package_version placement")

    target_schema = (
        _safe_schema(placement.promoted_schema_name)
        if placement.promoted_schema_name
        else promoted_package_schema_name(
            package_id=placement.package_id,
            package_version=placement.package_version,
        )
    )
    return StructuredTablePlacementDecision(
        mode=placement.mode,
        target_schema=target_schema,
        requires_package_binding=True,
        audit_evidence={
            "placement_mode": placement.mode,
            "package_id": placement.package_id,
            "package_version": placement.package_version,
            "promoted_schema_name": target_schema,
            "target_schema": target_schema,
        },
    )


def build_lineage_metadata(
    *,
    spec: StructuredTableSpec,
    source_url_id: int,
    source_capture_kind: str,
    source_capture_id: int,
    run_id: str,
    evidence_refs: tuple[str, ...] = (),
) -> dict[str, object]:
    spec = validate_structured_table_spec(spec)
    return {
        "_wa_source_url_id": source_url_id,
        "_wa_source_capture_kind": source_capture_kind,
        "_wa_source_capture_id": source_capture_id,
        "_wa_source_script_id": spec.owner_script_id,
        "_wa_source_script_version": spec.owner_script_version,
        "_wa_table_schema_version": spec.schema_version,
        "_wa_source_run_id": run_id,
        "_wa_ingested_at": datetime.now(UTC).isoformat(),
        "_wa_lineage_json": {
            "table_name": spec.table_name,
            "purpose": spec.purpose,
            "evidence_refs": list(evidence_refs),
        },
    }


def decide_ddl_gate(spec: StructuredTableSpec, context: DdlGateContext) -> DdlGateDecision:
    spec = validate_structured_table_spec(spec)
    placement = resolve_structured_table_target_schema(spec, context.placement)
    if context.requested_mode == "simulate":
        return _decision(
            spec,
            allowed=True,
            action="simulate_only",
            target_schema="public",
            reason="DDL simulation does not execute SQL",
            requires_public_gate=True,
            event_type="structured_table_ddl_simulate",
            reviewed=False,
            reviewer=context.reviewer,
            placement_evidence=placement.audit_evidence,
        )

    if context.requested_mode == "trial":
        if not context.trial_schema_name:
            return _decision(
                spec,
                allowed=False,
                action="blocked_trial_ddl",
                target_schema="trial",
                reason="trial schema is required for trial DDL",
                requires_public_gate=True,
                event_type="structured_table_ddl_blocked",
                reviewed=False,
                reviewer=context.reviewer,
                placement_evidence=placement.audit_evidence,
            )
        return _decision(
            spec,
            allowed=True,
            action="trial_schema_only",
            target_schema=_safe_schema(context.trial_schema_name),
            reason="DDL is limited to the isolated trial schema",
            requires_public_gate=True,
            event_type="structured_table_ddl_trial",
            reviewed=False,
            reviewer=context.reviewer,
            placement_evidence=placement.audit_evidence,
        )

    if context.requested_mode != "public":
        raise StructuredTableSpecError(f"Unsupported DDL gate mode: {context.requested_mode}")

    if not context.can_enable_real_ddl:
        return _decision(
            spec,
            allowed=False,
            action="blocked_public_ddl",
            target_schema=placement.target_schema,
            reason="script DDL gate is not satisfied",
            requires_public_gate=True,
            event_type="structured_table_ddl_blocked",
            reviewed=False,
            reviewer=context.reviewer,
            placement_evidence=placement.audit_evidence,
        )
    if context.review_event_type not in {"review", "re_review"}:
        return _decision(
            spec,
            allowed=False,
            action="blocked_public_ddl",
            target_schema=placement.target_schema,
            reason="review or re-review event is required for public DDL",
            requires_public_gate=True,
            event_type="structured_table_ddl_blocked",
            reviewed=False,
            reviewer=context.reviewer,
            placement_evidence=placement.audit_evidence,
        )
    return _decision(
        spec,
        allowed=True,
        action="promoted_package_schema_ddl_allowed" if placement.requires_package_binding else "public_ddl_allowed",
        target_schema=placement.target_schema,
        reason="script DDL gate and review event are satisfied",
        requires_public_gate=False,
        event_type=f"structured_table_ddl_{context.review_event_type}",
        reviewed=True,
        reviewer=context.reviewer,
        placement_evidence=placement.audit_evidence,
    )


def promoted_package_schema_name(*, package_id: int, package_version: int) -> str:
    if package_id <= 0:
        raise StructuredTableSpecError("package_id must be positive")
    if package_version <= 0:
        raise StructuredTableSpecError("package_version must be positive")
    return _safe_schema(f"pkg_{package_id}_v{package_version}")


def _safe_schema(value: str) -> str:
    try:
        return safe_sql_identifier(value)
    except ValueError as exc:
        raise StructuredTableSpecError(str(exc)) from exc


def _column_sql(column: StructuredColumnSpec) -> str:
    name = safe_sql_identifier(column.name)
    nullable = "" if column.nullable else " NOT NULL"
    return f"{name} {column.column_type}{nullable}"


def _metadata_column_sql() -> list[str]:
    required = {
        "_wa_source_url_id",
        "_wa_source_capture_kind",
        "_wa_source_script_id",
        "_wa_source_script_version",
        "_wa_table_schema_version",
        "_wa_source_run_id",
        "_wa_ingested_at",
        "_wa_lineage_json",
    }
    return [
        f"{name} {column_type}{' NOT NULL' if name in required else ''}"
        for name, column_type in ROW_METADATA_COLUMNS.items()
    ]


def _escape_comment(value: str) -> str:
    return value.replace("'", "''")


def _decision(
    spec: StructuredTableSpec,
    *,
    allowed: bool,
    action: str,
    target_schema: str,
    reason: str,
    requires_public_gate: bool,
    event_type: str,
    reviewed: bool,
    reviewer: str | None,
    placement_evidence: dict[str, object] | None = None,
) -> DdlGateDecision:
    audit_event: dict[str, object] = {
        "event_type": event_type,
        "source": "platform",
        "reviewed": reviewed,
        "script_id": spec.owner_script_id,
        "script_version": spec.owner_script_version,
        "schema_version": spec.schema_version,
        "table_name": spec.table_name,
        "target_schema": target_schema,
        "reason": reason,
    }
    if placement_evidence:
        audit_event.update(placement_evidence)
    if reviewer:
        audit_event["reviewer"] = reviewer
    return DdlGateDecision(
        allowed=allowed,
        action=action,
        target_schema=target_schema,
        reason=reason,
        requires_public_gate=requires_public_gate,
        audit_event=audit_event,
    )
