from __future__ import annotations

import ast
from pathlib import Path

from webarchiver.paths import DEFAULT_ROUTER_FILE_PATH
from webarchiver.settings import get_settings

ROUTER_FILE = DEFAULT_ROUTER_FILE_PATH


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
