from __future__ import annotations

import ast
from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.routes.exporter import export_router_file
from webarchiver.routes.repository import ScriptRouteRepository, normalize_apex_domain
from webarchiver.settings import get_settings

ROUTER_FILE = Path('/root/projects/webarchiver/scripts/router.py')


class RouterAdminError(RuntimeError):
    pass


def get_router_map() -> dict[str, str]:
    source = Path(get_settings().router_file_path).read_text(encoding='utf-8')
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == 'DOMAIN_SCRIPT_MAP' and isinstance(node.value, ast.Dict):
                    entries: dict[str, str] = {}
                    for key_node, value_node in zip(node.value.keys, node.value.values):
                        if isinstance(key_node, ast.Constant) and isinstance(value_node, ast.Constant):
                            entries[str(key_node.value)] = str(value_node.value)
                    return entries
    raise RouterAdminError('DOMAIN_SCRIPT_MAP not found in router.py')


def relative_script_path(script_path: str) -> str:
    resolved = Path(script_path).resolve()
    script_root = Path(get_settings().scripts_root).resolve()
    return str(resolved.relative_to(script_root))


def register_domain_script(apex_domain: str, relative_script_path: str) -> None:
    raise RouterAdminError('DB-backed route registration moved to API/repository layer')


def export_routes_to_router_file(db: Session) -> dict[str, str]:
    rows = ScriptRouteRepository(db).list_active_routes()
    mapping: dict[str, str] = {}
    for row in rows:
        domain_key = normalize_apex_domain(row.apex_domain)
        if domain_key in mapping:
            continue
        script = db.query(CrawlerScript).filter(CrawlerScript.id == row.script_id).one()
        try:
            mapping[domain_key] = relative_script_path(script.script_path)
        except ValueError as exc:
            raise RouterAdminError(
                f'script_path {script.script_path} is outside the router scripts root'
            ) from exc
    export_router_file(Path(get_settings().router_file_path), mapping)
    return mapping
