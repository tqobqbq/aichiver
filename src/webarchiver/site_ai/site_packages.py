from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.script_runtime.loader import get_script_root
from webarchiver.site_ai.contracts import (
    ChangePlan,
    ContractRoute,
    ExtractionContract,
    HtmlStructureAsserts,
    RecordAsserts,
    RecordIdentityContract,
    RecordSchemaContract,
    SemanticPolicyContract,
    SiteAiPackageManifest,
    StoragePolicy,
)
from webarchiver.site_ai.governance import create_staging_package
from webarchiver.site_ai.review_assets import GLOBAL_ASSETS


SITE_PACKAGES_DIRNAME = "site_packages"
CONTRACT_PATH = Path("contracts") / "extraction_contract.json"
CHANGE_LOG_PATH = "change_log.jsonl"
QUALITY_CASES_PATH = "quality_cases.jsonl"
CAPTURE_SCRIPT_PATH = Path("scripts") / "crawler.py"

_SAFE_APEX_RE = re.compile(r"[^a-z0-9.-]+")


class SitePackageError(RuntimeError):
    pass


def site_packages_root() -> Path:
    return get_script_root() / SITE_PACKAGES_DIRNAME


def site_package_dir(apex_hostname: str, *, root: Path | None = None) -> Path:
    base = root or site_packages_root()
    return base / safe_apex_folder(apex_hostname)


def safe_apex_folder(apex_hostname: str) -> str:
    text = str(apex_hostname or "").strip().lower().strip(".")
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    text = text.split(":", 1)[0].strip(".")
    text = _SAFE_APEX_RE.sub("-", text).strip(".-")
    if not text or text in {".", ".."} or ".." in text:
        raise ValueError("apex_hostname must resolve to a safe folder name")
    return text


def materialize_site_package(
    db: Session,
    *,
    script_id: int,
    source_script_path: str,
    apex_hostname: str,
    apex_domain_id: int | None = None,
    generated_spec: object | None = None,
    change_plan: object | None = None,
    root: Path | None = None,
) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise LookupError(f"script not found: {script_id}")

    source_path = Path(source_script_path).expanduser().resolve(strict=False)
    if not source_path.exists():
        raise FileNotFoundError(f"generated script source not found: {source_script_path}")

    package_dir = site_package_dir(apex_hostname, root=root)
    _ensure_package_dirs(package_dir)

    target_script_path = package_dir / CAPTURE_SCRIPT_PATH
    if source_path != target_script_path.resolve(strict=False):
        target_script_path.write_text(source_path.read_text(encoding="utf-8"), encoding="utf-8")

    spec_payload = _normalize_generated_spec_payload(generated_spec)
    plan = _change_plan_from_payload(change_plan, spec_payload=spec_payload)
    contract = _contract_from_generated_spec(
        spec_payload,
        apex_hostname=apex_hostname,
        fallback_script_path=str(CAPTURE_SCRIPT_PATH),
    )
    manifest = SiteAiPackageManifest(
        apex_hostname=apex_hostname,
        apex_domain_id=apex_domain_id,
        script_id=script_id,
        status="staging",
        storage_policy=plan.data_policy,
    )

    _write_json(package_dir / "manifest.json", manifest.model_dump(mode="json", exclude_none=True))
    contract_payload = contract.model_dump(mode="json", exclude_none=True)
    change_plan_payload = plan.model_dump(mode="json", exclude_none=True)
    _write_json(package_dir / CONTRACT_PATH, contract_payload)
    _write_json(package_dir / "change_plan.json", change_plan_payload)
    _append_change_log(package_dir, plan)
    _ensure_text(package_dir / QUALITY_CASES_PATH, "")
    _write_text(package_dir / "router.py", _router_source())
    _write_text(package_dir / "render.py", _render_source())
    _write_text(package_dir / "assertions.py", _assertions_source())
    _write_text(package_dir / "scripts" / "migrations.py", _migrations_source())
    _write_text(package_dir / "scripts" / "autonomous_daemon.py", _autonomous_daemon_source())
    _write_text(package_dir / "templates" / "record.html", _template_source())
    _ensure_text(package_dir / "notes" / "local_notes.md", "# Local notes\n")
    _ensure_text(package_dir / "notes" / "route_notes.md", "# Route notes\n")
    _ensure_text(package_dir / "notes" / "known_failures.md", "# Known failures\n")
    _ensure_text(package_dir / "prompts" / "local_prompt.md", "# Local prompt\n")
    _ensure_text(package_dir / "reviews" / "review_history.jsonl", "")
    _ensure_global_assets(root or site_packages_root())

    script.script_path = str(target_script_path)
    site_package = None
    trial_run = None
    if apex_domain_id is not None and isinstance(db, Session):
        site_package, trial_run = create_staging_package(
            db,
            apex_domain_id=apex_domain_id,
            apex_hostname=safe_apex_folder(apex_hostname),
            script_id=script_id,
            package_dir=package_dir,
            manifest=manifest,
            contract=contract,
            change_plan=change_plan_payload,
        )
    db.flush()
    return {
        "script_id": script_id,
        "site_package_id": site_package.id if site_package is not None else None,
        "trial_run_id": trial_run.id if trial_run is not None else None,
        "folder_id": safe_apex_folder(apex_hostname),
        "package_kind": "site_ai_apex_package",
        "apex_hostname": safe_apex_folder(apex_hostname),
        "folder_path": str(package_dir),
        "script_path": str(target_script_path),
        "router_path": str(package_dir / "router.py"),
        "render_path": str(package_dir / "render.py"),
        "assertions_path": str(package_dir / "assertions.py"),
        "manifest_path": str(package_dir / "manifest.json"),
        "contract_path": str(package_dir / CONTRACT_PATH),
        "change_plan_path": str(package_dir / "change_plan.json"),
    }


def load_package_manifest(package_dir: Path) -> SiteAiPackageManifest:
    return SiteAiPackageManifest.model_validate(_read_json(package_dir / "manifest.json"))


def load_extraction_contract(package_dir: Path) -> ExtractionContract:
    return ExtractionContract.model_validate(_read_json(package_dir / CONTRACT_PATH))


def _ensure_package_dirs(package_dir: Path) -> None:
    for relative in (
        Path("contracts"),
        Path("scripts"),
        Path("templates"),
        Path("prompts"),
        Path("notes"),
        Path("reviews"),
    ):
        (package_dir / relative).mkdir(parents=True, exist_ok=True)


def _ensure_global_assets(root: Path) -> None:
    for key, relative in GLOBAL_ASSETS.items():
        label = key.replace("_", " ").title()
        _ensure_text(root / relative, f"# {label}\n")


def _normalize_generated_spec_payload(value: object) -> dict[str, Any] | None:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        payload = value.model_dump(mode="json", exclude_none=True)
    elif isinstance(value, dict):
        payload = dict(value)
    else:
        raise TypeError("generated_spec must be a dict or pydantic model")
    return payload


def _change_plan_from_payload(value: object, *, spec_payload: dict[str, Any] | None) -> ChangePlan:
    if isinstance(value, ChangePlan):
        return value
    if isinstance(value, dict):
        try:
            return ChangePlan.model_validate(value)
        except ValidationError as exc:
            raise SitePackageError(f"invalid change_plan: {exc}") from exc
    return ChangePlan(
        decision="generate",
        reason="Generated apex-level site crawler package from G3 workflow output.",
        change_type="initial_site_package",
        data_policy=_storage_policy_from_spec(spec_payload),
        render_impact="Render uses package render.py and record_view data; raw HTML is not the production record.",
        rollback_plan="Freeze the apex route_script_id or restore the previous approved package tag.",
    )


def _storage_policy_from_spec(spec_payload: dict[str, Any] | None) -> StoragePolicy:
    save_policy = spec_payload.get("save_policy") if isinstance(spec_payload, dict) else None
    raw_policy = str(save_policy.get("raw_capture_policy", "structured_only")) if isinstance(save_policy, dict) else "structured_only"
    useful = save_policy.get("useful_information") if isinstance(save_policy, dict) else []
    store_body = any("body" in str(item).lower() or "text" in str(item).lower() or "content" in str(item).lower() for item in useful)
    return StoragePolicy(
        store_record_view=True,
        store_body=store_body,
        store_artifacts=[],
        use_global_url_table=True,
        use_global_capture_artifact_path=raw_policy == "required",
        use_custom_tables=False,
        url_storage_strategy="llm_decides",
    )


def _contract_from_generated_spec(
    spec_payload: dict[str, Any] | None,
    *,
    apex_hostname: str,
    fallback_script_path: str,
) -> ExtractionContract:
    if not spec_payload:
        return _fallback_contract(apex_hostname=apex_hostname, script_path=fallback_script_path)

    route_spec = spec_payload.get("route_spec") if isinstance(spec_payload, dict) else None
    extraction_spec = spec_payload.get("extraction_spec") if isinstance(spec_payload, dict) else None
    save_policy = spec_payload.get("save_policy") if isinstance(spec_payload, dict) else None

    routes_payload = route_spec.get("routes") if isinstance(route_spec, dict) else None
    routes: list[ContractRoute] = []
    if isinstance(routes_payload, list):
        for route in routes_payload:
            if not isinstance(route, dict):
                continue
            routes.append(
                ContractRoute(
                    name=str(route.get("name") or route.get("page_type") or "default"),
                    url_patterns=[str(item) for item in route.get("url_patterns") or ["*"]],
                    page_shape=str(route.get("page_type") or route.get("name") or "default_page"),
                    extractor=fallback_script_path,
                    renderer="templates/record.html",
                )
            )
    if not routes:
        routes = _fallback_routes(fallback_script_path)

    fields = extraction_spec.get("fields") if isinstance(extraction_spec, dict) else []
    required_fields = []
    optional_fields = []
    if isinstance(fields, list):
        for field in fields:
            if not isinstance(field, dict):
                continue
            name = str(field.get("name") or "").strip()
            if not name:
                continue
            if bool(field.get("required", False)):
                required_fields.append(name)
            else:
                optional_fields.append(name)
    if not required_fields:
        required_fields = ["source_url"]
    key_fields = extraction_spec.get("key_fields") if isinstance(extraction_spec, dict) else ["source_url"]
    record_type = str(extraction_spec.get("record_type") or "record") if isinstance(extraction_spec, dict) else "record"
    useful_data = save_policy.get("useful_information") if isinstance(save_policy, dict) else ["record fields chosen by LLM"]
    noise = save_policy.get("template_noise") if isinstance(save_policy, dict) else []

    return ExtractionContract(
        apex_hostname=safe_apex_folder(apex_hostname),
        routes=routes,
        record_schema=RecordSchemaContract(
            record_type=record_type,
            required_fields=[str(item) for item in required_fields],
            optional_fields=[str(item) for item in optional_fields],
            key_fields=[str(item) for item in key_fields or required_fields[:1]],
        ),
        record_identity=RecordIdentityContract(
            source_url_field="source_url" if "source_url" in {*required_fields, *optional_fields} else required_fields[0],
            render_key="source_url" if "source_url" in {*required_fields, *optional_fields} else required_fields[0],
        ),
        semantic_policy=SemanticPolicyContract(
            useful_data=[str(item) for item in useful_data or ["record fields chosen by LLM"]],
            noise_even_if_variable=[str(item) for item in noise or []],
            llm_decides_borderline_cases=True,
        ),
        html_structure_asserts=_html_asserts_from_spec(spec_payload, required_fields=required_fields),
        record_asserts=RecordAsserts(
            body_not_empty="body" in required_fields or "content" in required_fields,
            body_min_chars=0,
            title_min_chars=3 if "title" in required_fields else 0,
            artifact_refs_must_exist=True,
            render_must_include=required_fields[:5],
        ),
    )


def _html_asserts_from_spec(spec_payload: dict[str, Any], *, required_fields: list[str]) -> HtmlStructureAsserts:
    extraction_spec = spec_payload.get("extraction_spec") if isinstance(spec_payload, dict) else None
    selector_artifacts = extraction_spec.get("selector_artifacts") if isinstance(extraction_spec, dict) else None
    field_asserts = {}
    if isinstance(selector_artifacts, list):
        for artifact in selector_artifacts:
            if not isinstance(artifact, dict):
                continue
            field = str(artifact.get("field") or "").strip()
            if not field:
                continue
            region = str(artifact.get("dom_region") or "main")
            field_asserts[field] = {
                "required": field in required_fields,
                "allowed_ancestors": [region] if region != "unknown" else [],
                "forbidden_ancestors": ["nav", "footer", "aside", ".ad", ".recommend", ".pagination"],
            }
    return HtmlStructureAsserts(
        page_required_selectors=["main", "article"],
        field_asserts=field_asserts,
    )


def _fallback_contract(*, apex_hostname: str, script_path: str) -> ExtractionContract:
    return ExtractionContract(
        apex_hostname=safe_apex_folder(apex_hostname),
        routes=_fallback_routes(script_path),
        record_schema=RecordSchemaContract(
            record_type="record",
            required_fields=["source_url"],
            optional_fields=["title", "body"],
            key_fields=["source_url"],
        ),
        semantic_policy=SemanticPolicyContract(
            useful_data=["LLM-selected record_view fields"],
            noise_even_if_variable=["ads", "recommendations", "previous/next links", "pagination chrome"],
        ),
        html_structure_asserts=HtmlStructureAsserts(page_required_selectors=["main", "article"]),
        record_asserts=RecordAsserts(render_must_include=["source_url"]),
    )


def _fallback_routes(script_path: str) -> list[ContractRoute]:
    return [
        ContractRoute(
            name="default",
            url_patterns=["*"],
            page_shape="llm_selected_page",
            extractor=script_path,
            renderer="templates/record.html",
        )
    ]


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SitePackageError(f"site package file does not exist: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SitePackageError(f"site package file is invalid JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise SitePackageError(f"site package file must contain a JSON object: {path}")
    return payload


def _append_change_log(package_dir: Path, plan: ChangePlan) -> None:
    payload = {
        "recorded_at": datetime.now(UTC).isoformat(),
        **plan.model_dump(mode="json", exclude_none=True),
    }
    with (package_dir / CHANGE_LOG_PATH).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")


def _ensure_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(content, encoding="utf-8")


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _router_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "from pathlib import Path\n\n\n"
        "def route_url(url: str) -> str:\n"
        "    _ = url\n"
        "    return str(Path(__file__).parent / 'scripts' / 'crawler.py')\n"
    )


def _render_source() -> str:
    return """from __future__ import annotations

from html import escape
from pathlib import Path

from webarchiver.db.models import SiteAiRecordView
from webarchiver.db.session import SessionLocal
from webarchiver.site_ai.site_packages import load_package_manifest


_PACKAGE_DIR = Path(__file__).resolve().parent
_MANIFEST = load_package_manifest(_PACKAGE_DIR)


def get_record_by_url(url: str, *, db=None, stage: str = "production") -> list[dict[str, object]]:
    return _with_db(db, lambda session: [_record_summary(row) for row in _query_url(session, url, stage=stage)])


def render_url(url: str, *, db=None, stage: str = "production") -> dict[str, object]:
    return _with_db(db, lambda session: _render_rows(_query_url(session, url, stage=stage)))


def render_record(record_key: str, *, db=None, stage: str = "production") -> dict[str, object]:
    return _with_db(db, lambda session: _render_rows(_query_key(session, record_key, stage=stage)))


def _query_url(db, url: str, *, stage: str) -> list[SiteAiRecordView]:
    if _MANIFEST.apex_domain_id is None:
        return []
    return (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.apex_domain_id == _MANIFEST.apex_domain_id,
            SiteAiRecordView.source_url == url,
            SiteAiRecordView.stage == _stage(stage),
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiRecordView.id.asc())
        .all()
    )


def _query_key(db, record_key: str, *, stage: str) -> list[SiteAiRecordView]:
    if _MANIFEST.apex_domain_id is None:
        return []
    return (
        db.query(SiteAiRecordView)
        .filter(
            SiteAiRecordView.apex_domain_id == _MANIFEST.apex_domain_id,
            SiteAiRecordView.record_key == record_key,
            SiteAiRecordView.stage == _stage(stage),
            SiteAiRecordView.is_deleted.is_(False),
        )
        .order_by(SiteAiRecordView.id.asc())
        .all()
    )


def _render_rows(rows: list[SiteAiRecordView]) -> dict[str, object]:
    records = [dict(row.record_json or {}) for row in rows]
    sections = [_render_record(row, record) for row, record in zip(rows, records)]
    if not sections:
        sections = ["<p>No record_view is available for this URL yet.</p>"]
    return {
        "html": "<main>" + "".join(sections) + "</main>",
        "record_keys": [row.record_key for row in rows],
        "record_type": rows[0].record_type if rows else None,
        "script_version": _MANIFEST.package_version,
        "template_version": "record.html",
        "warnings": [],
    }


def _record_summary(row: SiteAiRecordView) -> dict[str, object]:
    record = dict(row.record_json or {})
    return {
        "record_key": row.record_key,
        "record_type": row.record_type,
        "source_url": row.source_url,
        "title": record.get("title"),
        "fields": record,
        "warnings": [],
    }


def _render_record(row: SiteAiRecordView, record: dict[str, object]) -> str:
    title = str(record.get("title") or row.record_key or row.source_url)
    fields = []
    for key, value in record.items():
        fields.append("<dt>" + escape(str(key)) + "</dt><dd>" + _render_value(value) + "</dd>")
    return (
        "<article data-record-key=\\"" + escape(row.record_key, quote=True) + "\\"><h1>"
        + escape(title)
        + "</h1><dl>"
        + "".join(fields)
        + "</dl></article>"
    )


def _render_value(value: object) -> str:
    if isinstance(value, str):
        return "<p>" + escape(value).replace("\\n", "<br>") + "</p>"
    return "<pre>" + escape(str(value)) + "</pre>"


def _stage(value: str) -> str:
    text = str(value or "").strip().lower()
    if text not in {"staging", "production"}:
        raise ValueError("stage must be staging or production")
    return text


def _with_db(db, fn):
    if db is not None:
        return fn(db)
    session = SessionLocal()
    try:
        return fn(session)
    finally:
        session.close()
"""


def _assertions_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "from webarchiver.site_ai.runtime_assertions import (\n"
        "    UnknownRoute,\n"
        "    assert_artifact_refs,\n"
        "    assert_html_structure,\n"
        "    assert_known_route,\n"
        "    assert_record_view,\n"
        "    assert_render_contains_record,\n"
        "    assert_render_result,\n"
        ")\n\n"
        "__all__ = [\n"
        "    'UnknownRoute',\n"
        "    'assert_artifact_refs',\n"
        "    'assert_html_structure',\n"
        "    'assert_known_route',\n"
        "    'assert_record_view',\n"
        "    'assert_render_contains_record',\n"
        "    'assert_render_result',\n"
        "]\n"
    )


def _migrations_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "def migration_plan() -> dict[str, object]:\n"
        "    return {\n"
        "        'profile': 'site-ai-migration-plan-v1',\n"
        "        'production_data_action': 'none',\n"
        "        'recrawl_needed': False,\n"
        "        'custom_tables': [],\n"
        "    }\n"
    )


def _autonomous_daemon_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "def autonomous_plan() -> dict[str, object]:\n"
        "    return {\n"
        "        'profile': 'site-ai-autonomous-daemon-plan-v1',\n"
        "        'enabled': False,\n"
        "        'requires_review_before_start': True,\n"
        "    }\n\n"
        "def run_once() -> dict[str, object]:\n"
        "    return {'status': 'disabled', 'reason': 'autonomy_not_approved'}\n"
    )


def _template_source() -> str:
    return (
        "<!doctype html>\n"
        "<html><head><meta charset=\"utf-8\"><title>{{ title }}</title></head>\n"
        "<body><main>{{ body }}</main></body></html>\n"
    )
