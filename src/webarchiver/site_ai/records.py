from __future__ import annotations

import json
from html import escape
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import SiteAiPackage, SiteAiRecordView
from webarchiver.site_ai.contracts import TemplateContract
from webarchiver.site_ai.runtime_assertions import assert_record_view


STAGING_STAGE = "staging"
PRODUCTION_STAGE = "production"


def record_views_from_result(result: dict[str, object], *, url: str) -> list[dict[str, Any]]:
    candidates = result.get("saved_records")
    if isinstance(candidates, list):
        records = [dict(item) for item in candidates if isinstance(item, dict)]
    else:
        record = result.get("record_view")
        records = [dict(record)] if isinstance(record, dict) else []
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
) -> list[SiteAiRecordView]:
    rows: list[SiteAiRecordView] = []
    normalized_stage = _stage(stage)
    for record in records:
        assert_record_view(record, contract)
        schema, payload = contract.resolve_record(record)
        record_key = _record_key(payload, schema.key_fields)
        source_url = str(
            payload.get(contract.record_identity.source_url_field)
            or record.get(contract.record_identity.source_url_field)
            or record.get("source_url")
            or ""
        ).strip()
        row = (
            db.query(SiteAiRecordView)
            .filter(
                SiteAiRecordView.site_package_id == package.id,
                SiteAiRecordView.stage == normalized_stage,
                SiteAiRecordView.staging_run_id == staging_run_id,
                SiteAiRecordView.record_key == record_key,
                SiteAiRecordView.is_deleted.is_(False),
            )
            .one_or_none()
        )
        if row is None:
            row = SiteAiRecordView(
                apex_domain_id=package.apex_domain_id,
                site_package_id=package.id,
                script_id=script_id if script_id is not None else package.script_id,
                source_url=source_url,
                record_key=record_key,
                record_type=schema.record_type,
                stage=normalized_stage,
                staging_run_id=staging_run_id,
                record_json=_record_json(record),
                artifact_refs_json=_artifact_refs(payload),
            )
            db.add(row)
        else:
            row.source_url = source_url
            row.script_id = script_id if script_id is not None else package.script_id
            row.record_type = schema.record_type
            row.record_json = _record_json(record)
            row.artifact_refs_json = _artifact_refs(payload)
        rows.append(row)
    db.flush()
    return rows


def clear_staging_records(db: Session, *, package: SiteAiPackage) -> int:
    rows = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == STAGING_STAGE,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .all()
    )
    for row in rows:
        row.is_deleted = True
    db.flush()
    return len(rows)


def promote_staging_records(db: Session, *, package: SiteAiPackage) -> int:
    existing = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == PRODUCTION_STAGE,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .all()
    )
    for row in existing:
        row.is_deleted = True
    staging = (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.site_package_id == package.id,
            SiteAiRecordView.stage == STAGING_STAGE,
            SiteAiRecordView.is_deleted.is_(False),
        )
        .all()
    )
    for row in staging:
        row.stage = PRODUCTION_STAGE
        row.staging_run_id = ""
    db.flush()
    return len(staging)


def records_for_url(
    db: Session,
    *,
    apex_domain_id: int,
    url: str,
    stage: str = PRODUCTION_STAGE,
) -> list[SiteAiRecordView]:
    return (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.apex_domain_id == apex_domain_id,
            SiteAiRecordView.source_url == url,
            SiteAiRecordView.stage == _stage(stage),
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiRecordView.id.asc())
        .all()
    )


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


def _record_key(record: dict[str, Any], key_fields: list[str]) -> str:
    values = [str(record.get(field) or "").strip() for field in key_fields]
    key = " | ".join(value for value in values if value)
    return key or str(record.get("source_url") or record.get("url") or "").strip()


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
