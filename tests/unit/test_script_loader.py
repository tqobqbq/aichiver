from pathlib import Path

from webarchiver.script_runtime.loader import load_script_module


def test_can_load_domain_script_module() -> None:
    path = Path(__file__).resolve().parents[2] / "scripts" / "domain" / "example_com.py"
    module = load_script_module(str(path))
    assert hasattr(module, 'capture_url')
    assert hasattr(module, 'render_view')
