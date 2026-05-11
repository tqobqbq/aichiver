from __future__ import annotations

from pathlib import Path
import importlib.util
import sys

from webarchiver.paths import scripts_root


def _load_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'Could not load {path.name}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_baseline_module = _load_module(
    scripts_root() / "system" / "baseline_script_base.py",
    "webarchiver_baseline_script_base",
)
_post_baseline_module = _load_module(
    scripts_root() / "system" / "post_script_base.py",
    "webarchiver_post_baseline_script_base",
)

BaselineCrawlerScript = _baseline_module.BaselineCrawlerScript
PostBaselineCrawlerScript = _post_baseline_module.PostBaselineCrawlerScript
