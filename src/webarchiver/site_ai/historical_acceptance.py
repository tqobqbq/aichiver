from __future__ import annotations

from pathlib import Path

import xxhash
from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, CrawlerScript, SiteAiPackage, SiteAiRecordView
from webarchiver.site_ai.artifact_refs import (
    SourceCaptureArtifactRef,
    source_capture_artifact_ref_from_record,
)
from webarchiver.site_ai.contracts import SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.execution_assertions import drift_evidence
from webarchiver.site_ai.kadoa_gate import validate_historical_acceptance
from webarchiver.site_ai.package_lineage_identity import (
    load_bound_package_manifest,
    lock_deployed_predecessor,
)
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.storage.factory import build_artifact_storage


MAX_HISTORICAL_ACCEPTANCE_RECORDS = 4096
MAX_HISTORICAL_ARTIFACT_BYTES_PER_ITEM = 128 * 1024 * 1024
MAX_HISTORICAL_ARTIFACT_TOTAL_BYTES = 512 * 1024 * 1024
MAX_HISTORICAL_CONTENT_TYPE_VARIANTS_PER_ARTIFACT = 8
MAX_HISTORICAL_DECODED_HTML_BYTES = 512 * 1024 * 1024


def assert_historical_acceptance(db: Session, *, package: SiteAiPackage) -> None:
    """Kadoa acceptance gate: rewritten packages must preserve historical records."""
    try:
        manifest = load_bound_package_manifest(package)
        if package.id is None or package.script_id is None:
            raise SitePackageError("candidate package identity is incomplete")
        predecessor = lock_deployed_predecessor(
            db,
            apex_domain_id=int(package.apex_domain_id),
            apex_hostname=package.apex_hostname,
            target_script_id=int(package.script_id),
            rewritten_by_package_id=int(package.id),
        )
        declared = [
            crawler
            for crawler in manifest.crawlers
            if crawler.supersedes is not None
        ]
        superseded_script_ids = sorted(
            {int(crawler.supersedes) for crawler in declared}
        )
        if predecessor is None:
            if superseded_script_ids:
                raise SitePackageError(
                    "candidate supersedes has no deployed predecessor"
                )
            return
        candidate_ids = {int(crawler.script_id) for crawler in manifest.crawlers}
        if (
            any(not crawler.active for crawler in declared)
            or len(declared) != len(superseded_script_ids)
            or len(declared) > 1
            or any(
                script_id not in predecessor.active_script_ids
                or script_id in candidate_ids
                for script_id in superseded_script_ids
            )
        ):
            raise SitePackageError(
                "candidate supersedes does not match its deployed predecessor"
            )
    except SitePackageError as exc:
        raise SiteAiAssertionError(
            "historical lineage proof failed",
            failure_kind="historical_acceptance_fail",
            evidence={
                "candidate_package_id": getattr(package, "id", None),
                "lineage_error": str(exc),
            },
        ) from exc

    previous = predecessor.package
    old_rows_query = db.query(SiteAiRecordView).filter(
        SiteAiRecordView.site_package_id == previous.id,
        SiteAiRecordView.stage == "production",
        SiteAiRecordView.is_deleted.is_(False),
    )
    if superseded_script_ids:
        old_rows_query = old_rows_query.filter(SiteAiRecordView.script_id.in_(superseded_script_ids))
    old_rows = (
        old_rows_query.order_by(SiteAiRecordView.id.asc())
        .limit(MAX_HISTORICAL_ACCEPTANCE_RECORDS + 1)
        .all()
    )
    if len(old_rows) > MAX_HISTORICAL_ACCEPTANCE_RECORDS:
        raise SiteAiAssertionError(
            "historical acceptance exceeds its record limit",
            failure_kind="historical_acceptance_fail",
            evidence={
                "previous_package_id": previous.id,
                "candidate_package_id": package.id,
                "record_count_limit": MAX_HISTORICAL_ACCEPTANCE_RECORDS,
            },
        )
    if not old_rows:
        return
    old_payloads = [record_payload(row) for row in old_rows]
    new_payloads = candidate_reextract_payloads(db, package=package, historical_rows=old_rows)
    old_meta_by_script_id = historical_codec_meta_by_script_id(
        db,
        package=previous,
        rows=old_rows,
    )
    issues: list[dict[str, object]] = []
    checked_records = 0
    for row, old_payload, new_payload in zip(old_rows, old_payloads, new_payloads, strict=True):
        old_meta = old_meta_by_script_id.get(row.script_id, previous.contract_json)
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
    refs: list[SourceCaptureArtifactRef] = []
    missing_ref_count = 0
    invalid_refs: list[tuple[int | None, str]] = []
    for row in historical_rows:
        try:
            ref = source_capture_artifact_ref_from_record(row.record_json or {})
        except ValueError as exc:
            invalid_refs.append((getattr(row, "id", None), str(exc)))
            continue
        if ref is None:
            missing_ref_count += 1
        else:
            refs.append(ref)
    if not refs or missing_ref_count or invalid_refs:
        evidence: dict[str, object] = {
            "candidate_package_id": package.id,
            "historical_record_count": len(historical_rows),
            "missing_source_capture_ref_count": missing_ref_count,
            "invalid_source_capture_ref_count": len(invalid_refs),
        }
        if invalid_refs:
            evidence["invalid_record_id"] = invalid_refs[0][0]
            evidence["invalid_source_capture_ref"] = invalid_refs[0][1]
        raise SiteAiAssertionError(
            "historical source capture references are incomplete or invalid",
            failure_kind="historical_acceptance_fail",
            evidence=evidence,
        )
    from webarchiver.replay.render_interpretation import _decode_with_charset_detection
    from webarchiver.script_runtime.loader import load_script_module
    from webarchiver.site_ai.codec_loader import load_codec
    from webarchiver.site_ai.template_tree import assert_extract

    artifact_ids = {ref.artifact_id for ref in refs}
    artifacts = (
        db.query(Artifact)
        .filter(
            Artifact.id.in_(artifact_ids),
            Artifact.is_deleted.is_(False),
        )
        .all()
    )
    artifacts_by_id = {int(artifact.id): artifact for artifact in artifacts}
    missing_artifact_ids = sorted(artifact_ids - set(artifacts_by_id))
    if missing_artifact_ids:
        raise SiteAiAssertionError(
            "historical artifact is missing",
            failure_kind="historical_acceptance_fail",
            evidence={
                "candidate_package_id": package.id,
                "artifact_id": missing_artifact_ids[0],
                "missing_artifact_count": len(missing_artifact_ids),
            },
        )
    # The budget follows actual storage work: each immutable Artifact is read
    # and verified once even when several historical rows reference it.
    total_artifact_bytes = 0
    size_by_artifact_id: dict[int, int] = {}
    for artifact_id in sorted(artifact_ids):
        artifact = artifacts_by_id[artifact_id]
        size_bytes = artifact.size_bytes
        if (
            isinstance(size_bytes, bool)
            or not isinstance(size_bytes, int)
            or size_bytes < 0
        ):
            raise SiteAiAssertionError(
                "historical artifact has an invalid stored size",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "artifact_id": artifact_id,
                    "status": "invalid_artifact_size",
                },
            )
        if size_bytes > MAX_HISTORICAL_ARTIFACT_BYTES_PER_ITEM:
            raise SiteAiAssertionError(
                "historical artifact exceeds its item size limit",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "artifact_id": int(artifact.id),
                    "size_bytes": size_bytes,
                    "size_bytes_limit": MAX_HISTORICAL_ARTIFACT_BYTES_PER_ITEM,
                },
            )
        total_artifact_bytes += size_bytes
        if total_artifact_bytes > MAX_HISTORICAL_ARTIFACT_TOTAL_BYTES:
            raise SiteAiAssertionError(
                "historical artifacts exceed their total size limit",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "total_size_bytes": total_artifact_bytes,
                    "total_size_bytes_limit": MAX_HISTORICAL_ARTIFACT_TOTAL_BYTES,
                },
            )
        size_by_artifact_id[artifact_id] = size_bytes

    content_types_by_artifact_id: dict[int, set[str]] = {}
    for ref in refs:
        variants = content_types_by_artifact_id.setdefault(ref.artifact_id, set())
        variants.add(ref.content_type)
        if len(variants) > MAX_HISTORICAL_CONTENT_TYPE_VARIANTS_PER_ARTIFACT:
            raise SiteAiAssertionError(
                "historical artifact has too many content type variants",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "artifact_id": ref.artifact_id,
                    "content_type_variant_limit": (
                        MAX_HISTORICAL_CONTENT_TYPE_VARIANTS_PER_ARTIFACT
                    ),
                    "status": "content_type_variant_limit",
                },
            )
    storage = build_artifact_storage()
    html_by_ref: dict[tuple[int, str], str] = {}
    decoded_html_bytes = 0
    for artifact_id in sorted(artifact_ids):
        artifact = artifacts_by_id[artifact_id]
        try:
            raw = storage.get_bytes(artifact.storage_path)
        except FileNotFoundError as exc:
            raise SiteAiAssertionError(
                "historical artifact bytes are missing",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "artifact_id": artifact_id,
                    "storage_path": artifact.storage_path,
                },
            ) from exc
        actual_hash = xxhash.xxh3_128_hexdigest(raw)
        expected_size = size_by_artifact_id[artifact_id]
        if len(raw) != expected_size or actual_hash != str(artifact.content_hash):
            raise SiteAiAssertionError(
                "historical artifact bytes failed integrity validation",
                failure_kind="historical_acceptance_fail",
                evidence={
                    "candidate_package_id": package.id,
                    "artifact_id": artifact_id,
                    "expected_size_bytes": expected_size,
                    "actual_size_bytes": len(raw),
                    "expected_content_hash": str(artifact.content_hash),
                    "actual_content_hash": actual_hash,
                },
            )
        for content_type in sorted(content_types_by_artifact_id[artifact_id]):
            html, ok, error = _decode_with_charset_detection(
                raw,
                content_type=content_type,
            )
            if not ok or html is None:
                raise SiteAiAssertionError(
                    "historical artifact cannot be decoded",
                    failure_kind="historical_acceptance_fail",
                    evidence={
                        "candidate_package_id": package.id,
                        "artifact_id": artifact_id,
                        "decode_error": error,
                    },
                )
            remaining_html_bytes = (
                MAX_HISTORICAL_DECODED_HTML_BYTES - decoded_html_bytes
            )
            html_bytes = _bounded_utf8_size(
                html,
                limit=remaining_html_bytes,
            )
            if html_bytes > remaining_html_bytes:
                raise SiteAiAssertionError(
                    "historical decoded HTML exceeds its cache limit",
                    failure_kind="historical_acceptance_fail",
                    evidence={
                        "candidate_package_id": package.id,
                        "artifact_id": artifact_id,
                        "decoded_html_bytes_limit": (
                            MAX_HISTORICAL_DECODED_HTML_BYTES
                        ),
                        "status": "decoded_html_cache_limit",
                    },
                )
            decoded_html_bytes += html_bytes
            html_by_ref[(artifact_id, content_type)] = html
        del raw

    payloads: list[dict[str, object]] = []
    router = None
    router_path = Path(package.package_path) / "router.py"
    if router_path.is_file():
        router = load_script_module(str(router_path))
    codec_by_script_path: dict[str, object] = {}
    for row, ref in zip(historical_rows, refs, strict=True):
        artifact_id = ref.artifact_id
        html = html_by_ref[(artifact_id, ref.content_type)]
        script_path = route_candidate_script(router, package.package_path, str(row.source_url))
        if script_path not in codec_by_script_path:
            codec_by_script_path[script_path] = load_codec(
                Path(package.package_path),
                script_path=script_path,
            )
        plan = codec_by_script_path[script_path]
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


def _bounded_utf8_size(value: str, *, limit: int) -> int:
    """Return the exact UTF-8 size, stopping as soon as ``limit`` is exceeded."""
    total = 0
    for char in value:
        codepoint = ord(char)
        total += (
            1
            if codepoint <= 0x7F
            else 2
            if codepoint <= 0x7FF
            else 3
            if codepoint <= 0xFFFF
            else 4
        )
        if total > limit:
            break
    return total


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


def historical_codec_meta_by_script_id(
    db: Session,
    *,
    package: SiteAiPackage,
    rows: list[SiteAiRecordView],
) -> dict[int | None, object]:
    from webarchiver.site_ai.codec_loader import load_codec
    from webarchiver.site_ai.errors import SitePackageError

    script_ids = {
        int(row.script_id)
        for row in rows
        if isinstance(row.script_id, int)
        and not isinstance(row.script_id, bool)
        and row.script_id > 0
    }
    scripts = (
        db.query(CrawlerScript).filter(CrawlerScript.id.in_(script_ids)).all()
        if script_ids
        else []
    )
    scripts_by_id = {int(script.id): script for script in scripts}
    meta_by_script_id: dict[int | None, object] = {None: package.contract_json}
    for script_id in sorted(script_ids):
        script = scripts_by_id.get(script_id)
        if script is None:
            meta_by_script_id[script_id] = package.contract_json
            continue
        try:
            meta_by_script_id[script_id] = dict(
                load_codec(
                    Path(package.package_path),
                    script_path=script.script_path,
                ).meta
            )
        except SitePackageError as exc:
            legacy_without_routed_codec = (
                "crawler codec not found" in str(exc)
                or "crawler script path escapes package root" in str(exc)
            )
            if not legacy_without_routed_codec:
                raise
            meta_by_script_id[script_id] = package.contract_json
    return meta_by_script_id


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
    "assert_historical_acceptance",
    "candidate_reextract_payloads",
    "historical_codec_meta_by_script_id",
    "record_key_fields",
    "record_payload",
    "route_candidate_script",
    "schema_migration",
    "superseded_script_ids_for_package",
]
