from pathlib import Path
from unittest.mock import patch

from webarchiver.router_admin import (
    get_router_map,
    relative_script_path,
)
import webarchiver.router_admin as router_admin


def test_router_admin_helpers_exist() -> None:
    assert callable(get_router_map)
    assert callable(relative_script_path)


def test_register_domain_script_is_removed() -> None:
    assert not hasattr(router_admin, "register_domain_script")


def test_relative_script_path_uses_configured_scripts_root(tmp_path) -> None:
    scripts_root = tmp_path / "scripts"
    script_path = scripts_root / "domain" / "example.py"
    script_path.parent.mkdir(parents=True)
    script_path.write_text("# test", encoding="utf-8")

    with patch("webarchiver.router_admin.get_settings", create=True) as mock_get_settings:
        mock_get_settings.return_value = type(
            "Settings",
            (),
            {
                "scripts_root": str(scripts_root),
                "router_file_path": str(tmp_path / "router.py"),
            },
        )()
        assert relative_script_path(str(script_path)) == "domain/example.py"


def test_get_router_map_uses_configured_router_file(tmp_path) -> None:
    router_file = tmp_path / "router.py"
    router_file.write_text(
        "DOMAIN_SCRIPT_MAP = {'configured.example': 'domain/configured.py'}\n",
        encoding="utf-8",
    )

    with patch("webarchiver.router_admin.get_settings", create=True) as mock_get_settings:
        mock_get_settings.return_value = type(
            "Settings",
            (),
            {
                "scripts_root": str(tmp_path / "scripts"),
                "router_file_path": str(router_file),
            },
        )()
        assert get_router_map() == {"configured.example": "domain/configured.py"}


def test_export_routes_to_router_file_is_removed() -> None:
    assert not hasattr(router_admin, "export_routes_to_router_file")
