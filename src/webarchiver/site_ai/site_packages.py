from __future__ import annotations

import json
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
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
)
from webarchiver.site_ai.governance import create_staging_package
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, copytree_no_symlinks, resolve_under
from webarchiver.site_ai.review_assets import GLOBAL_ASSETS
from webarchiver.site_ai.template_tree.tool import page_required_selectors as template_tree_page_required_selectors


SITE_PACKAGES_DIRNAME = "site_packages"
SITE_AI_STAGING_DIRNAME = ".site_ai_staging"
CONTRACT_PATH = Path("contracts") / "extraction_contract.json"
CHANGE_LOG_PATH = "change_log.jsonl"
QUALITY_CASES_PATH = "quality_cases.jsonl"
PRIMARY_SCRIPT_PATH = Path("0.py")

_SAFE_APEX_RE = re.compile(r"[^a-z0-9.-]+")


class SitePackageError(RuntimeError):
    pass


def site_packages_root() -> Path:
    return get_script_root() / SITE_PACKAGES_DIRNAME


def staging_packages_root() -> Path:
    """Non-production root for not-yet-approved packages.

    A sibling of ``site_packages`` (never under it). Every backend materializes a
    candidate here first; production ``site_packages/<apex_id>/`` is written only by
    :func:`promote_site_package_files` at human approval, so a rejected/discarded
    package is fully removable by :func:`discard_review_package_files` and production
    is never touched before approval.
    """
    return get_script_root() / SITE_AI_STAGING_DIRNAME


def site_package_dir(apex_domain_id: int, *, root: Path | None = None) -> Path:
    base = root or site_packages_root()
    return base / str(_positive_apex_domain_id(apex_domain_id))


def _positive_apex_domain_id(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("apex_domain_id must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("apex_domain_id must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError("apex_domain_id must be a positive integer")
    return parsed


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
    template_structure: dict | None = None,
    root: Path | None = None,
) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise LookupError(f"script not found: {script_id}")

    source_path = Path(source_script_path).expanduser().resolve(strict=False)
    if not source_path.exists():
        raise FileNotFoundError(f"generated script source not found: {source_script_path}")

    if apex_domain_id is None:
        raise SitePackageError("apex_domain_id is required for site package materialization")

    if root is not None:
        try:
            assert_no_symlinks(root, label="site package root")
            package_dir = resolve_under(root, str(_positive_apex_domain_id(apex_domain_id)), label="site package dir")
        except PathSafetyError as exc:
            raise SitePackageError(str(exc)) from exc
    else:
        package_dir = site_package_dir(apex_domain_id).resolve(strict=False)
    try:
        assert_no_symlinks(package_dir, label="site package")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    _ensure_package_dirs(package_dir)

    spec_payload = _normalize_generated_spec_payload(generated_spec)
    plan = _change_plan_from_payload(change_plan, spec_payload=spec_payload)
    contract = _contract_from_generated_spec(
        spec_payload,
        apex_hostname=apex_hostname,
        fallback_script_path=str(PRIMARY_SCRIPT_PATH),
        template_structure=template_structure,
    )
    contract = _numbered_contract(contract)
    route_script_paths = _route_script_paths(contract)
    route_script_ids = _materialize_route_scripts(
        db,
        source_path=source_path,
        package_dir=package_dir,
        route_script_paths=route_script_paths,
        primary_script=script,
    )
    primary_script_path = route_script_paths[0]
    primary_script_id = route_script_ids[primary_script_path]
    manifest = SiteAiPackageManifest(
        apex_hostname=apex_hostname,
        apex_domain_id=apex_domain_id,
        script_id=primary_script_id,
        status="staging",
        entrypoints={
            "router": "router.py",
            "assertions": "assertions.py",
        },
        storage_policy=plan.data_policy,
    )

    _write_json(package_dir / "manifest.json", manifest.model_dump(mode="json", exclude_none=True))
    contract_payload = contract.model_dump(mode="json", exclude_none=True)
    change_plan_payload = plan.model_dump(mode="json", exclude_none=True)
    _write_json(package_dir / CONTRACT_PATH, contract_payload)
    _write_json(package_dir / "change_plan.json", change_plan_payload)
    if isinstance(template_structure, dict) and template_structure:
        _write_json(package_dir / "contracts" / "template_tree.json", template_structure)
        _persist_render_template(package_dir, template_structure)
    _append_change_log(package_dir, plan)
    _ensure_text(package_dir / QUALITY_CASES_PATH, "")
    _write_text(package_dir / "router.py", _router_source(_route_file_ids(contract)))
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

    site_package = None
    trial_run = None
    if apex_domain_id is not None and isinstance(db, Session):
        site_package, trial_run = create_staging_package(
            db,
            apex_domain_id=apex_domain_id,
            apex_hostname=safe_apex_folder(apex_hostname),
            script_id=primary_script_id,
            package_dir=package_dir,
            manifest=manifest,
            contract=contract,
            change_plan=change_plan_payload,
        )
    db.flush()
    return {
        "script_id": primary_script_id,
        "site_package_id": site_package.id if site_package is not None else None,
        "trial_run_id": trial_run.id if trial_run is not None else None,
        "folder_id": apex_domain_id,
        "package_kind": "site_ai_apex_package",
        "apex_hostname": safe_apex_folder(apex_hostname),
        "folder_path": str(package_dir),
        "script_path": str(package_dir / primary_script_path),
        "route_scripts": [
            {"script_id": route_script_ids[path], "script_path": str(package_dir / path), "package_relative_path": path}
            for path in route_script_paths
        ],
        "router_path": str(package_dir / "router.py"),
        "assertions_path": str(package_dir / "assertions.py"),
        "manifest_path": str(package_dir / "manifest.json"),
        "contract_path": str(package_dir / CONTRACT_PATH),
        "change_plan_path": str(package_dir / "change_plan.json"),
    }


def promote_site_package_files(db: Session, *, package: Any) -> Path:
    source_dir = Path(package.package_path).expanduser().resolve(strict=False)
    target_dir = site_package_dir(int(package.apex_domain_id)).resolve(strict=False)
    if not source_dir.is_dir():
        raise SitePackageError(f"site package source does not exist: {source_dir}")
    try:
        assert_no_symlinks(source_dir, label="site package")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    if source_dir == target_dir:
        return target_dir
    target_parent = target_dir.parent
    target_parent.mkdir(parents=True, exist_ok=True)
    temp_dir = target_parent / f".{target_dir.name}.promote.tmp"
    if temp_dir.exists():
        shutil.rmtree(temp_dir)
    try:
        copytree_no_symlinks(source_dir, temp_dir)
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    if target_dir.exists():
        shutil.rmtree(target_dir)
    temp_dir.replace(target_dir)
    _rewrite_script_paths_under(db, source_dir=source_dir, target_dir=target_dir)
    package.package_path = str(target_dir)
    _ensure_global_assets(site_packages_root())
    return target_dir


def discard_review_package_files(*, package: Any) -> bool:
    path = Path(package.package_path).expanduser().resolve(strict=False)
    production_root = site_packages_root().resolve(strict=False)
    if not path.exists() or _path_is_under(path, production_root):
        return False
    shutil.rmtree(path)
    return True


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
    spec_plan = spec_payload.get("change_plan") if isinstance(spec_payload, dict) else None
    if isinstance(spec_plan, dict):
        try:
            return ChangePlan.model_validate(spec_plan)
        except ValidationError as exc:
            raise SitePackageError(f"invalid generated_spec.change_plan: {exc}") from exc
    raise SitePackageError("generated_spec.change_plan is required")


def _contract_from_generated_spec(
    spec_payload: dict[str, Any] | None,
    *,
    apex_hostname: str,
    fallback_script_path: str,
    template_structure: dict | None = None,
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
                    extractor=_route_extractor_path(route, fallback_script_path=fallback_script_path),
                    renderer="templates/record.html",
                    required_selectors=_route_required_selectors(route),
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
        html_structure_asserts=_html_asserts_from_spec(
            spec_payload, required_fields=required_fields, template_structure=template_structure
        ),
        record_asserts=RecordAsserts(
            body_not_empty="body" in required_fields or "content" in required_fields,
            body_min_chars=0,
            title_min_chars=3 if "title" in required_fields else 0,
            artifact_refs_must_exist=True,
            render_must_include=required_fields[:5],
        ),
    )


def _html_asserts_from_spec(
    spec_payload: dict[str, Any],
    *,
    required_fields: list[str],
    template_structure: dict | None = None,
) -> HtmlStructureAsserts:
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
    required_selectors = ["main", "article"]
    if isinstance(template_structure, dict):
        derived = template_tree_page_required_selectors(template_structure)
        if derived:
            required_selectors = derived
    return HtmlStructureAsserts(
        page_required_selectors=required_selectors,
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


def _route_script_paths(contract: ExtractionContract) -> list[str]:
    paths: list[str] = []
    for route in contract.routes:
        path = _safe_package_relative_script_path(route.extractor)
        if path not in paths:
            paths.append(path)
    return paths or [str(PRIMARY_SCRIPT_PATH)]


def _numbered_contract(contract: ExtractionContract) -> ExtractionContract:
    routes = [route.model_copy(update={"extractor": f"{index}.py"}) for index, route in enumerate(contract.routes)]
    return contract.model_copy(update={"routes": routes})


def _route_file_ids(contract: ExtractionContract) -> dict[str, int]:
    file_ids: dict[str, int] = {}
    for route in contract.routes:
        try:
            file_ids[route.name] = int(Path(route.extractor).stem)
        except ValueError as exc:
            raise SitePackageError(f"route extractor must be a numbered Python file: {route.extractor}") from exc
    return file_ids


def _materialize_route_scripts(
    db: Session,
    *,
    source_path: Path,
    package_dir: Path,
    route_script_paths: list[str],
    primary_script: CrawlerScript,
) -> dict[str, int]:
    source = source_path.read_text(encoding="utf-8")
    route_ids: dict[str, int] = {}
    for index, relative in enumerate(route_script_paths):
        target = package_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source_path != target.resolve(strict=False):
            target.write_text(source, encoding="utf-8")
        script = primary_script if index == 0 else _script_for_path(db, str(target))
        script.script_path = str(target)
        script.status = ScriptStatus.TRIAL
        script.is_active = False
        route_ids[relative] = int(script.id)
    return route_ids


def _script_for_path(db: Session, script_path: str) -> CrawlerScript:
    row = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if row is not None:
        return row
    row = CrawlerScript(script_path=script_path, status=ScriptStatus.TRIAL, is_active=False)
    db.add(row)
    db.flush()
    return row


def _rewrite_script_paths_under(db: Session, *, source_dir: Path, target_dir: Path) -> None:
    rows = db.query(CrawlerScript).all()
    for row in rows:
        old_path = Path(row.script_path).expanduser().resolve(strict=False)
        if not _path_is_under(old_path, source_dir):
            continue
        relative = old_path.relative_to(source_dir)
        row.script_path = str(target_dir / relative)


def _path_is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _route_extractor_path(route: dict[str, Any], *, fallback_script_path: str) -> str:
    raw = route.get("extractor")
    if isinstance(raw, str) and raw.strip():
        return _safe_package_relative_script_path(raw)
    name = str(route.get("name") or "").strip().lower()
    slug = re.sub(r"[^a-z0-9_]+", "_", name).strip("_") or Path(fallback_script_path).stem or "crawler"
    if slug[0].isdigit():
        slug = f"route_{slug}"
    return f"{slug}.py"


def _safe_package_relative_script_path(value: str) -> str:
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        raise SitePackageError("route extractor path is required")
    if text.startswith("/"):
        raise SitePackageError("route extractor path must be package relative")
    parts = [part for part in text.split("/") if part]
    if any(part in {".", ".."} for part in parts):
        raise SitePackageError("route extractor path must stay inside package")
    if not parts[-1].endswith(".py"):
        raise SitePackageError("route extractor path must be a Python file")
    return "/".join(parts)


def _route_required_selectors(route: dict[str, Any]) -> list[str]:
    selectors = route.get("required_selectors")
    if not isinstance(selectors, list):
        return []
    return [str(selector).strip() for selector in selectors if str(selector).strip()]


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _persist_render_template(package_dir: Path, template_structure: dict) -> None:
    """Persist the primary page-type's renderable wrapper artifact (§5/§6).

    Written as ``contracts/template.json``; the package's render_url loads it to
    fill holes from each record (falling back to the generic dump when absent).
    """
    templates = template_structure.get("templates")
    if not isinstance(templates, list) or not templates:
        return
    artifact = templates[0].get("template") if isinstance(templates[0], dict) else None
    if isinstance(artifact, dict) and artifact.get("parts"):
        _write_json(package_dir / "contracts" / "template.json", artifact)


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


def _router_source(route_file_ids: dict[str, int]) -> str:
    route_file_ids_literal = repr(dict(sorted(route_file_ids.items())))
    return f"""from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
from urllib.parse import urlparse

from webarchiver.site_ai.site_packages import load_extraction_contract


_PACKAGE_DIR = Path(__file__).resolve().parent
_CONTRACT = load_extraction_contract(_PACKAGE_DIR)
_ROUTE_FILE_IDS = {route_file_ids_literal}


def route_name(url: str) -> str | None:
    parsed = urlparse(url)
    candidates = [url, parsed.path or "/"]
    for route in _CONTRACT.routes:
        patterns = route.url_patterns or ["*"]
        for pattern in patterns:
            if any(_match(candidate, pattern) for candidate in candidates):
                return route.name
    return None


def route_url(url: str) -> str:
    name = route_name(url)
    if name is None:
        return ""
    file_id = _ROUTE_FILE_IDS.get(name)
    if file_id is None:
        return ""
    return str((_PACKAGE_DIR / (str(file_id) + ".py")).resolve(strict=False))


def _match(value: str, pattern: str) -> bool:
    text = str(pattern or "").strip()
    if not text:
        return False
    if text == "*":
        return True
    if fnmatch(value, text):
        return True
    return text.startswith("/") and fnmatch(urlparse(value).path or "/", text)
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
        "        'enabled': True,\n"
        "        'requires_review_before_start': True,\n"
        "        'owns_queue': True,\n"
        "    }\n\n"
        "def run_once() -> dict[str, object]:\n"
        "    return {'status': 'idle', 'reason': 'no_autonomous_queue_item'}\n"
    )


def _template_source() -> str:
    return (
        "<!doctype html>\n"
        "<html><head><meta charset=\"utf-8\"><title>{{ title }}</title></head>\n"
        "<body><main>{{ body }}</main></body></html>\n"
    )
