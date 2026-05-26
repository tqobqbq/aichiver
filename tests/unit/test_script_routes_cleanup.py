from __future__ import annotations

from pathlib import Path

import webarchiver.db.models as models


ROOT = Path(__file__).resolve().parents[2]


def test_db_backed_script_routes_runtime_is_removed() -> None:
    assert not hasattr(models, "ScriptRoute")
    assert not (ROOT / "src/webarchiver/routes/__init__.py").exists()
    assert not (ROOT / "src/webarchiver/routes/repository.py").exists()
    assert not (ROOT / "src/webarchiver/routes/resolver.py").exists()


def test_final_schema_excludes_legacy_script_routes_table() -> None:
    assert "script_routes" not in models.Base.metadata.tables


def test_extract_apex_domain_lives_in_domain_helpers() -> None:
    from webarchiver.domains import extract_apex_domain

    assert extract_apex_domain("https://www.example.com/path") == "example.com"
