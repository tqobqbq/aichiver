from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from webarchiver.paths import DEFAULT_SCRIPTS_ROOT
from webarchiver.settings import get_settings

SCRIPT_ROOT = DEFAULT_SCRIPTS_ROOT


class ScriptNotFoundError(RuntimeError):
    pass


def get_script_root() -> Path:
    return Path(get_settings().scripts_root).expanduser().resolve(strict=False)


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
