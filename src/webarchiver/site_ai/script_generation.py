from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.ai.generated_policy import (
    ALLOWED_GENERATED_TRANSPORTS,
    build_generated_capability_policy,
    validate_generated_script_name,
    validate_generated_script_tables,
    validate_generated_transport,
)
from webarchiver.paths import DEFAULT_GENERATED_SCRIPTS_DIR
from webarchiver.script_runtime.templates import validate_script_template_logic, write_script_template
from webarchiver.settings import get_settings


DEFAULT_GENERATED_DIR = DEFAULT_GENERATED_SCRIPTS_DIR


def get_generated_scripts_dir() -> Path:
    return Path(get_settings().generated_scripts_dir).expanduser().resolve(strict=False)


def generate_script_file(
    name: str,
    module_capture_transport: str,
    script_tables: list[str] | None = None,
    extra_logic: dict | None = None,
    output_dir: str | Path | None = None,
) -> str:
    name = validate_generated_script_name(name)
    module_capture_transport = validate_generated_transport(module_capture_transport)
    script_tables = script_tables or [f"{name}_records"]
    script_tables = validate_generated_script_tables(script_tables)
    extra_logic = _extra_logic_with_capability_policy(
        name=name,
        module_capture_transport=module_capture_transport,
        script_tables=script_tables,
        extra_logic=extra_logic,
    )
    generated_dir = Path(output_dir).expanduser().resolve(strict=False) if output_dir is not None else get_generated_scripts_dir()
    file_path = generated_dir / f"{name}.py"
    class_name = "".join(part.capitalize() for part in name.split("_")) + "Script"
    return write_script_template(
        file_path=str(file_path),
        class_name=class_name,
        module_capture_transport=module_capture_transport,
        script_tables=script_tables,
        extra_logic=extra_logic,
    )


def _extra_logic_with_capability_policy(
    *,
    name: str,
    module_capture_transport: str,
    script_tables: list[str],
    extra_logic: dict | None,
) -> dict:
    normalized = dict(extra_logic or {})
    validate_script_template_logic(normalized)
    existing_policy = normalized.get("capability_policy")
    if existing_policy is not None:
        if not isinstance(existing_policy, dict) or existing_policy.get("status") != "allowed":
            raise ValueError("capability_policy must be allowed")
        try:
            revalidated_policy = build_generated_capability_policy(
                script_name=name,
                transport=module_capture_transport,
                script_tables=script_tables,
                requested_capabilities=existing_policy.get("requested_capabilities"),
                extraction_schema=normalized.get("extraction_schema"),
            )
        except ValueError as exc:
            raise ValueError("capability_policy must be allowed") from exc
        if revalidated_policy["status"] != "allowed":
            raise ValueError("capability_policy must be allowed")
        normalized["capability_policy"] = revalidated_policy
        return normalized

    policy = build_generated_capability_policy(
        script_name=name,
        transport=module_capture_transport,
        script_tables=script_tables,
        requested_capabilities=list(ALLOWED_GENERATED_TRANSPORTS[module_capture_transport]),
        extraction_schema=normalized.get("extraction_schema"),
    )
    if policy["status"] != "allowed":
        raise ValueError("capability_policy must be allowed")
    normalized["capability_policy"] = policy
    return normalized


def register_generated_script(db: Session, script_path: str) -> CrawlerScript:
    row = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if row:
        return row
    row = CrawlerScript(script_path=script_path, status=ScriptStatus.TRIAL, is_active=False)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _generate_script_from_plan(plan: dict, *, output_dir: str | Path | None = None) -> dict:
    script_path = generate_script_file(
        name=str(plan["script_name"]),
        module_capture_transport=str(plan["transport"]),
        script_tables=[str(item) for item in plan.get("script_tables", [])],
        extra_logic=dict(plan.get("template_hints") or {}),
        output_dir=output_dir,
    )
    return {
        "script_name": str(plan["script_name"]),
        "script_path": script_path,
    }
