from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType


SCRIPT_ROOT = Path("/root/projects/webarchiver/scripts")
ROUTER_PATH = SCRIPT_ROOT / "router.py"


class ScriptNotFoundError(RuntimeError):
    pass


def _load_router_module() -> ModuleType:
    return load_script_module(str(ROUTER_PATH))


def load_script_module(script_path: str) -> ModuleType:
    path = Path(script_path)
    if not path.exists():
        raise ScriptNotFoundError(f"Script not found: {script_path}")
    module_name = f"webarchiver_script_{path.stem}_{abs(hash(str(path)))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ScriptNotFoundError(f"Could not load script: {script_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def resolve_script_for_url(url: str) -> ModuleType:
    router_module = _load_router_module()
    script_path = router_module.route_url(url)
    if not script_path:
        raise ScriptNotFoundError(f"No script routed for URL: {url}")
    return load_script_module(script_path)
