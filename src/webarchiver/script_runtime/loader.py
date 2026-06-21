from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path
from types import ModuleType

from webarchiver.paths import DEFAULT_SCRIPTS_ROOT
from webarchiver.settings import get_settings

SCRIPT_ROOT = DEFAULT_SCRIPTS_ROOT
_CACHE_LOCK = threading.RLock()
_MODULE_CACHE: dict[tuple[str, int, int], ModuleType] = {}


class ScriptNotFoundError(RuntimeError):
    pass


def get_script_root() -> Path:
    return Path(get_settings().scripts_root).expanduser().resolve(strict=False)


def load_script_module(script_path: str) -> ModuleType:
    path = Path(script_path).expanduser().resolve(strict=False)
    if not path.exists():
        raise ScriptNotFoundError(f"Script not found: {script_path}")
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _CACHE_LOCK:
        cached = _MODULE_CACHE.get(key)
        if cached is not None:
            return cached
    module_name = f"webarchiver_script_{path.stem}_{abs(hash(key))}"
    module = _load_source_module(module_name, path)
    with _CACHE_LOCK:
        cached = _MODULE_CACHE.get(key)
        if cached is not None:
            return cached
        _MODULE_CACHE[key] = module
    return module


def _load_source_module(module_name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None:
        raise ScriptNotFoundError(f"Could not load script: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
        exec(code, module.__dict__)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def clear_script_module_cache() -> None:
    with _CACHE_LOCK:
        _MODULE_CACHE.clear()
