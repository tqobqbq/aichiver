from pathlib import Path
from unittest.mock import patch

from webarchiver.script_loader import load_script_module, resolve_script_for_url


def test_can_load_domain_script_module() -> None:
    path = Path(__file__).resolve().parents[2] / "scripts" / "domain" / "example_com.py"
    module = load_script_module(str(path))
    assert hasattr(module, 'capture_url')
    assert hasattr(module, 'render_view')


def test_resolve_script_for_url_uses_configured_router_file(tmp_path) -> None:
    scripts_root = tmp_path / "scripts"
    domain_dir = scripts_root / "domain"
    domain_dir.mkdir(parents=True)
    script_path = domain_dir / "custom.py"
    script_path.write_text(
        "def capture_url(workspace_id, script_id, url, **kwargs):\n"
        "    return {'capture_kind': 'get', 'capture_id': 1}\n\n"
        "def render_view(capture_id):\n"
        "    return '<html></html>'\n",
        encoding="utf-8",
    )
    router_path = scripts_root / "router.py"
    router_path.write_text(
        "from pathlib import Path\n\n"
        "def route_url(url):\n"
        "    return str((Path(__file__).resolve().parent / 'domain' / 'custom.py').resolve())\n",
        encoding="utf-8",
    )

    settings = type(
        "Settings",
        (),
        {
            "scripts_root": str(scripts_root),
            "router_file_path": str(router_path),
        },
    )()

    with patch("webarchiver.script_loader.get_settings", return_value=settings):
        module = resolve_script_for_url("https://example.com")

    assert Path(module.__file__).resolve() == script_path.resolve()
