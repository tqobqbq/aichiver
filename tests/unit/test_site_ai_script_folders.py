from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.site_ai.script_folders import materialize_script_folder


def test_materialize_script_folder_uses_script_id_as_folder_name(tmp_path, monkeypatch) -> None:
    scripts_root = tmp_path / "scripts"
    source = tmp_path / "generated.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")

    script = SimpleNamespace(id=17, script_path=str(source))
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.return_value = query

    monkeypatch.setattr("webarchiver.site_ai.script_folders.get_script_root", lambda: scripts_root)

    result = materialize_script_folder(
        db,
        script_id=17,
        source_script_path=str(source),
        apex_domain_id=5,
    )

    assert result["folder_id"] == 17
    assert result["script_path"] == str(scripts_root / "17" / "crawler.py")
    assert script.script_path == result["script_path"]
    assert (scripts_root / "17" / "crawler.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert "def route_url" in (scripts_root / "17" / "router.py").read_text(encoding="utf-8")
    assert (scripts_root / "17" / "manifest.json").exists()
    db.flush.assert_called_once()
