from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.generated_policy import (
    validate_generated_script_name,
    validate_generated_script_tables,
    validate_generated_transport,
)
from webarchiver.paths import DEFAULT_GENERATED_SCRIPTS_DIR
from webarchiver.script_templates import write_script_template
from webarchiver.settings import get_settings


DEFAULT_GENERATED_DIR = DEFAULT_GENERATED_SCRIPTS_DIR


def get_generated_scripts_dir() -> Path:
    return Path(get_settings().generated_scripts_dir).expanduser().resolve(strict=False)


def generate_script_file(
    name: str,
    module_capture_transport: str,
    script_tables: list[str] | None = None,
    extra_logic: dict | None = None,
) -> str:
    name = validate_generated_script_name(name)
    module_capture_transport = validate_generated_transport(module_capture_transport)
    script_tables = script_tables or [f"{name}_records"]
    script_tables = validate_generated_script_tables(script_tables)
    generated_dir = get_generated_scripts_dir()
    file_path = generated_dir / f"{name}.py"
    class_name = "".join(part.capitalize() for part in name.split("_")) + "Script"
    return write_script_template(
        file_path=str(file_path),
        class_name=class_name,
        module_capture_transport=module_capture_transport,
        script_tables=script_tables,
        extra_logic=extra_logic or {},
    )


def register_generated_script(db: Session, script_path: str) -> CrawlerScript:
    row = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if row:
        return row
    row = CrawlerScript(script_path=script_path, status=ScriptStatus.TRIAL, is_active=True)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
