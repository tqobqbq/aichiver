from pathlib import Path
from sqlalchemy.orm import Session
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.paths import DEFAULT_SCRIPTS_ROOT
from webarchiver.router_admin import (
    RouterAdminError,
    export_routes_to_router_file,
    get_router_map,
    register_domain_script,
    relative_script_path,
)


def test_router_admin_helpers_exist() -> None:
    assert callable(get_router_map)
    assert callable(register_domain_script)
    assert callable(relative_script_path)


def test_register_domain_script_raises() -> None:
    with pytest.raises(RouterAdminError, match="DB-backed route registration"):
        register_domain_script("example.com", "domain/example.py")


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


def test_export_routes_to_router_file_queries_db(monkeypatch) -> None:
    script_route = MagicMock(apex_domain="example.com", script_id=7)
    duplicate = MagicMock(apex_domain="example.com", script_id=8)
    crawler_script = MagicMock(script_path=str(DEFAULT_SCRIPTS_ROOT / "domain" / "example.py"))

    db = MagicMock(spec=Session)
    db.query.return_value.filter.return_value.one.return_value = crawler_script

    repository = MagicMock()
    repository.list_active_routes.return_value = [script_route, duplicate]

    monkeypatch.setattr("webarchiver.router_admin.ScriptRouteRepository", MagicMock(return_value=repository))
    monkeypatch.setattr("webarchiver.router_admin.ROUTER_FILE", MagicMock())
    monkeypatch.setattr("webarchiver.router_admin.export_router_file", MagicMock())

    mapping = export_routes_to_router_file(db)

    assert mapping == {"example.com": "domain/example.py"}
    repository.list_active_routes.assert_called_once_with()
    assert db.query.call_count == 1


def test_export_routes_to_router_file_relative_path_error(monkeypatch) -> None:
    script_route = MagicMock(apex_domain="other.com", script_id=9)
    crawler_script = MagicMock(script_path="/tmp/outside/root.py")

    db = MagicMock(spec=Session)
    db.query.return_value.filter.return_value.one.return_value = crawler_script

    repository = MagicMock()
    repository.list_active_routes.return_value = [script_route]

    monkeypatch.setattr("webarchiver.router_admin.ScriptRouteRepository", MagicMock(return_value=repository))
    monkeypatch.setattr("webarchiver.router_admin.export_router_file", MagicMock())

    with pytest.raises(RouterAdminError, match="script_path /tmp/outside/root.py is outside the router scripts root"):
        export_routes_to_router_file(db)
