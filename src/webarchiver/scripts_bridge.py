from __future__ import annotations

from pathlib import Path
import importlib.util
import sys

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_BASELINE_PATH = _PROJECT_ROOT / 'scripts' / 'system' / 'baseline_script_base.py'
_POST_BASELINE_PATH = _PROJECT_ROOT / 'scripts' / 'system' / 'post_script_base.py'


def _load_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'Could not load {path.name}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_baseline_module = _load_module(_BASELINE_PATH, 'webarchiver_baseline_script_base')
_post_baseline_module = _load_module(_POST_BASELINE_PATH, 'webarchiver_post_baseline_script_base')

BaselineCrawlerScript = _baseline_module.BaselineCrawlerScript
PostBaselineCrawlerScript = _post_baseline_module.PostBaselineCrawlerScript
