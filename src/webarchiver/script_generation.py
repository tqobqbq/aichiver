from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.router_admin import register_domain_script
from webarchiver.script_templates import write_script_template
from webarchiver.settings import get_settings


DEFAULT_GENERATED_DIR = Path('/root/projects/webarchiver/scripts/generated')


def generate_script_file(name: str, module_capture_transport: str, script_tables: list[str] | None = None, extra_logic: dict | None = None) -> str:
    script_tables = script_tables or [f"{name}_records"]
    generated_dir = Path(get_settings().generated_scripts_dir)
    file_path = generated_dir / f"{name}.py"
    class_name = ''.join(part.capitalize() for part in name.split('_')) + 'Script'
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


def register_generated_script_for_domain(db: Session, script_path: str, apex_domain: str) -> CrawlerScript:
    script = register_generated_script(db, script_path)
    relative = str(Path(script_path).resolve().relative_to(Path(get_settings().scripts_root).resolve()))
    register_domain_script(apex_domain, relative)
    return script
