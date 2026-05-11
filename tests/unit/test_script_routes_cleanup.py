from __future__ import annotations

import importlib.util
from pathlib import Path

import webarchiver.db.models as models


ROOT = Path(__file__).resolve().parents[2]


def _load_migration(name: str):
    path = ROOT / "migrations" / "versions" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_db_backed_script_routes_runtime_is_removed() -> None:
    assert not hasattr(models, "ScriptRoute")
    assert not (ROOT / "src/webarchiver/routes/__init__.py").exists()
    assert not (ROOT / "src/webarchiver/routes/repository.py").exists()
    assert not (ROOT / "src/webarchiver/routes/resolver.py").exists()


def test_script_routes_cleanup_migration_drops_legacy_table() -> None:
    migration = _load_migration("0010_drop_script_routes.py")

    assert migration.revision == "0010_drop_script_routes"
    assert migration.down_revision == "0009_cleanup_identity_workspace_schema"
    assert migration.LEGACY_SCRIPT_ROUTE_TABLE == "script_routes"


def test_extract_apex_domain_lives_in_domain_helpers() -> None:
    from webarchiver.domains import extract_apex_domain

    assert extract_apex_domain("https://www.example.com/path") == "example.com"
