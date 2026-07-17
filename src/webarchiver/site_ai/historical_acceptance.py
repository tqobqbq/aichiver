from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript, SiteAiPackage, SiteAiRecordView
from webarchiver.route_packages.lifecycle import PRODUCTION_PACKAGE_STATUSES
from webarchiver.site_ai.contracts import SiteAiPackageManifest
from webarchiver.site_ai.execution_assertions import drift_evidence
from webarchiver.site_ai.kadoa_gate import validate_historical_acceptance
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.storage.factory import build_artifact_storage


def assert_historical_acceptance(db: Session, *, package: SiteAiPackage) -> None:
    """Kadoa acceptance gate: rewritten packages must preserve historical records."""
    superseded_script_ids = superseded_script_ids_for_package(package)
    previous = (
        db.query(SiteAiPackage)
        .join(SiteAiRecordView, SiteAiRecordView.site_package_id == SiteAiPackage.id)
        .filter(
            SiteAiPackage.apex_domain_id == package.apex_domain_id,
            SiteAiPackage.id != package.id,
            SiteAiPackage.status.in_(PRODUCTION_PACKAGE_STATUSES),
            SiteAiRecordView.stage == "production",
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )
    if previous is None:
        return
    old_rows_query = db.query(SiteAiRecordView).filter(
        SiteAiRecordView.site_package_id == previous.id,
        SiteAiRecordView.stage == "production",
        SiteAiRecordView.is_deleted.is_(False),
    )
    if superseded_script_ids:
        old_rows_query = old_rows_query.filter(SiteAiRecordView.script_id.in_(superseded_script_ids))
    old_rows = old_rows_query.order_by(SiteAiRecordView.id.asc()).all()
    if not old_rows:
        return
    old_payloads = [record_payload(row) for row in old_rows]
    new_payloads = candidate_reextract_payloads(db, package=package, historical_rows=old_rows)
    issues: list[dict[str, object]] = []
    checked_records = 0
    for row, old_payload, new_payload in zip(old_rows, old_payloads, new_payloads, strict=True):
        old_meta = historical_codec_meta(db, package=previous, row=row)
        new_meta = new_payload.pop("_codec_meta", None)
        try:
            old_payload, old_form = _resolve_acceptance_payload(old_meta, old_payload)
            new_payload, new_form = _resolve_acceptance_payload(new_meta, new_payload)
        except ValueError as exc:
            raise SiteAiAssertionError(
                "historical record cannot select a oneof schema",
                failure_kind="historical_acceptance_fail",
                evidence={"record_id": row.id, "schema_error": str(exc)},
            ) from exc
        result = validate_historical_acceptance(
            [old_payload],
            [new_payload],
            old_key_fields=record_key_fields(old_meta, form=old_form),
            new_key_fields=record_key_fields(new_meta, form=new_form),
            schema_migration=schema_migration(new_meta),
        )
        checked_records += result.checked_records
        if not result.accepted:
            issues.extend(result.to_json()["issues"])
    if not issues:
        return
    raise SiteAiAssertionError(
        "historical record acceptance gate failed",
        failure_kind="historical_acceptance_fail",
        evidence={
            "previous_package_id": previous.id,
            "candidate_package_id": package.id,
            "reextract_used": True,
            "status": "rejected",
            "checked_records": checked_records,
            "issues": issues,
        },
    )


def superseded_script_ids_for_package(package: SiteAiPackage) -> list[int]:
    manifest = package.manifest_json if isinstance(package.manifest_json, dict) else {}
    try:
        parsed = SiteAiPackageManifest.model_validate(manifest)
    except Exception:
        return []
    ids = [row.supersedes for row in parsed.crawlers if row.supersedes is not None]
    return sorted({int(value) for value in ids if isinstance(value, int) and not isinstance(value, bool) and value > 0})


def record_payload(row: SiteAiRecordView) -> dict[str, object]:
    record = dict(row.record_json or {})
    quality = record.pop("_codec_quality", None)
    payload: dict[str, object] = {"record": record}
    if isinstance(quality, dict):
        payload["quality"] = quality
    return payload


def candidate_reextract_payloads(
    db: Session,
    *,
    package: SiteAiPackage,
    historical_rows: list[SiteAiRecordView],
) -> list[dict[str, object]]:
    """Re-run the candidate codec against historical artifact HTML."""
    refs = [artifact_id_from_record(row.record_json or {}) for row in historical_rows]
    missing_ref_count = sum(ref is None for ref in refs)
    if not refs or missing_ref_count:
        raise SiteAiAssertionError(
            "historical artifact references are incomplete",
            failure_kind="historical_acceptance_fail",
            evidence={
                "candidate_package_id": package.id,
                "historical_record_count": len(historical_rows),
                "missing_artifact_ref_count": missing_ref_count or len(historical_rows),
            },
        )
    from webarchiver.db.models import Artifact
    from webarchiver.replay.render_interpretation import _decode_with_charset_detection
    from webarchiver.script_runtime.loader import load_script_module
    from webarchiver.site_ai.codec_loader import load_codec
    from webarchiver.site_ai.template_tree import assert_extract

    storage = build_artifact_storage()
    payloads: list[dict[str, object]] = []
    router = None
    router_path = Path(package.package_path) / "router.py"
    if router_path.is_file():
        router = load_script_module(str(router_path))
    for row, artifact_id in zip(historical_rows, refs, strict=True):
        artifact = db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
        if artifact is None:
            raise SiteAiAssertionError(
                "historical artifact is missing",
                failure_kind="historical_acceptance_fail",
                evidence={"candidate_package_id": package.id, "artifact_id": artifact_id},
            )
        try:
            raw = storage.get_bytes(artifact.storage_path)
        except FileNotFoundError as exc:
            raise SiteAiAssertionError(
                "historical artifact bytes are missing",
                failure_kind="historical_acceptance_fail",
                evidence={"candidate_package_id": package.id, "artifact_id": artifact_id, "storage_path": artifact.storage_path},
            ) from exc
        html, ok, error = _decode_with_charset_detection(raw, content_type="text/html")
        if not ok or html is None:
            raise SiteAiAssertionError(
                "historical artifact cannot be decoded",
                failure_kind="historical_acceptance_fail",
                evidence={"candidate_package_id": package.id, "artifact_id": artifact_id, "decode_error": error},
            )
        script_path = route_candidate_script(router, package.package_path, str(row.source_url))
        plan = load_codec(Path(package.package_path), script_path=script_path)
        result = assert_extract(plan, html)
        if result.status != "ok":
            raise SiteAiAssertionError(
                "candidate codec failed on historical artifact",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "artifact_id": artifact_id,
                    "url": row.source_url,
                    "status": result.status,
                    **drift_evidence([item.to_json() for item in result.drift], package_path=package.package_path),
                    "quality": result.quality,
                },
            )
        record = dict(result.extracted)
        record.setdefault("source_url", row.source_url)
        payloads.append(
            {
                "record": record,
                "quality": result.quality,
                "residual_breakdown": result.residual_breakdown,
                "status": result.status,
                "drift": [item.to_json() for item in result.drift],
                "_codec_meta": dict(plan.meta),
            }
        )
    return payloads


def artifact_id_from_record(record: dict[str, object]) -> int | None:
    refs = record.get("artifact_refs")
    if not isinstance(refs, dict):
        return None
    candidates = [refs.get("useful_payload"), *refs.values()]
    for item in candidates:
        if isinstance(item, dict):
            value = item.get("artifact_id")
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
    return None


def route_candidate_script(router: object | None, package_path: str, url: str) -> str | None:
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        raise SiteAiAssertionError(
            "candidate package router is missing route_url",
            failure_kind="historical_acceptance_fail",
            evidence={"candidate_package_path": package_path, "url": url, "status": "unrouted"},
        )
    routed = route_url(url)
    if not isinstance(routed, str) or not routed.strip():
        raise SiteAiAssertionError(
            "candidate package router did not select a script for historical artifact",
            failure_kind="historical_acceptance_fail",
            evidence={"candidate_package_path": package_path, "url": url, "status": "unrouted"},
        )
    package_dir = Path(package_path).expanduser().resolve(strict=False)
    routed_path = Path(routed).expanduser()
    resolved = routed_path.resolve(strict=False) if routed_path.is_absolute() else (package_dir / routed_path).resolve(strict=False)
    try:
        resolved.relative_to(package_dir)
    except ValueError as exc:
        raise SiteAiAssertionError(
            "candidate package router selected a script outside the package",
            failure_kind="historical_acceptance_fail",
            evidence={"candidate_package_path": package_path, "url": url, "status": "unrouted", "script_path": routed},
        ) from exc
    return str(resolved)


def historical_codec_meta(db: Session, *, package: SiteAiPackage, row: SiteAiRecordView) -> object:
    from webarchiver.site_ai.codec_loader import load_codec
    from webarchiver.site_ai.errors import SitePackageError

    script = db.query(CrawlerScript).filter(CrawlerScript.id == row.script_id).one_or_none()
    if script is not None:
        try:
            return dict(load_codec(Path(package.package_path), script_path=script.script_path).meta)
        except SitePackageError as exc:
            legacy_without_routed_codec = (
                "crawler codec not found" in str(exc)
                or "crawler script path escapes package root" in str(exc)
            )
            if not legacy_without_routed_codec:
                raise
    return package.contract_json


def record_key_fields(contract_json: object, *, form: str | None = None) -> list[str]:
    contract = contract_json if isinstance(contract_json, dict) else {}
    schema = contract.get("record_schema") if isinstance(contract.get("record_schema"), dict) else {}
    forms = schema.get("oneof_forms")
    if isinstance(forms, dict):
        if form is None:
            keys_by_form = {
                tuple(_normalized_key_fields(value))
                for value in forms.values()
                if isinstance(value, dict)
            }
            if len(keys_by_form) == 1:
                return list(next(iter(keys_by_form)))
            raise ValueError("record form is required when oneof_forms use different key_fields")
        selected = forms.get(form)
        if not isinstance(selected, dict):
            raise ValueError(f"record form {form!r} is not declared in record_schema.oneof_forms")
        return _normalized_key_fields(selected)
    return _normalized_key_fields(schema)


def _normalized_key_fields(schema: object) -> list[str]:
    schema = schema if isinstance(schema, dict) else {}
    keys = schema.get("key_fields")
    if not isinstance(keys, list):
        return ["source_url"]
    normalized = [str(item).strip() for item in keys if str(item).strip()]
    return normalized or ["source_url"]


def _resolve_acceptance_payload(
    contract_json: object,
    payload: dict[str, object],
) -> tuple[dict[str, object], str | None]:
    record = payload.get("record")
    if not isinstance(record, dict):
        return payload, None
    contract = contract_json if isinstance(contract_json, dict) else {}
    schema = contract.get("record_schema") if isinstance(contract.get("record_schema"), dict) else {}
    forms = schema.get("oneof_forms")
    if not isinstance(forms, dict):
        return payload, None

    candidates: list[tuple[str, dict[str, object]]] = []
    direct_form = record.get("form")
    if isinstance(direct_form, str) and direct_form.strip():
        if direct_form.strip() not in forms:
            raise ValueError(f"record form {direct_form.strip()!r} is not declared in record_schema.oneof_forms")
        candidates.append((direct_form.strip(), dict(record)))
    for container, value in record.items():
        if not isinstance(value, dict):
            continue
        nested_form = value.get("form")
        if not isinstance(nested_form, str) or nested_form.strip() not in forms:
            continue
        if container in value:
            raise ValueError(f"root-oneof payload contains reserved container field {container!r}")
        resolved = {**record, **value}
        resolved.pop(container, None)
        candidates.append((nested_form.strip(), resolved))
    if not candidates:
        raise ValueError("record form is required for record_schema.oneof_forms")
    if len(candidates) != 1:
        raise ValueError("record form is ambiguous across oneof payloads")
    form, resolved = candidates[0]
    return {**payload, "record": resolved}, form


def schema_migration(contract_json: object) -> dict[str, object] | None:
    contract = contract_json if isinstance(contract_json, dict) else {}
    migration = contract.get("schema_migration")
    return dict(migration) if isinstance(migration, dict) else None


__all__ = [
    "artifact_id_from_record",
    "assert_historical_acceptance",
    "candidate_reextract_payloads",
    "historical_codec_meta",
    "record_key_fields",
    "record_payload",
    "route_candidate_script",
    "schema_migration",
    "superseded_script_ids_for_package",
]
