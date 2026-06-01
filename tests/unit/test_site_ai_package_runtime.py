import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.site_ai.package_runtime import (
    get_record_by_url,
    package_dir_from_script_path,
    render_record,
    render_url,
)


def _write_package(tmp_path):
    package_dir = tmp_path / "site_packages" / "example.com"
    (package_dir / "scripts").mkdir(parents=True)
    (package_dir / "manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "site_ai_apex_package",
                "apex_hostname": "example.com",
                "status": "approved",
                "entrypoints": {
                    "router": "router.py",
                    "render": "render.py",
                    "assertions": "assertions.py",
                    "capture": "scripts/crawler.py",
                },
                "capabilities": ["render_url"],
            }
        ),
        encoding="utf-8",
    )
    (package_dir / "render.py").write_text(
        "def get_record_by_url(url):\n"
        "    return [{'record_key': url, 'record_type': 'article', 'source_url': url, 'title': 'Title'}]\n\n"
        "def render_url(url):\n"
        "    return {'html': '<main>Title Body</main>', 'record_keys': [url], 'record_type': 'article'}\n\n"
        "def render_record(record_key):\n"
        "    return {'html': '<main>' + record_key + '</main>', 'record_keys': [record_key]}\n",
        encoding="utf-8",
    )
    script_path = package_dir / "scripts" / "crawler.py"
    script_path.write_text("VALUE = 1\n", encoding="utf-8")
    return package_dir, script_path


def test_package_runtime_loads_stable_render_interface(tmp_path) -> None:
    package_dir, script_path = _write_package(tmp_path)

    assert package_dir_from_script_path(script_path) == package_dir

    records = get_record_by_url(package_dir, "https://example.com/a")
    rendered = render_url(package_dir, "https://example.com/a")
    rendered_record = render_record(package_dir, "https://example.com/a")

    assert records[0].record_key == "https://example.com/a"
    assert records[0].fields == {}
    assert rendered.html == "<main>Title Body</main>"
    assert rendered.record_keys == ["https://example.com/a"]
    assert rendered_record.html == "<main>https://example.com/a</main>"


def test_script_execution_renders_site_ai_url_from_apex_package(tmp_path) -> None:
    _package_dir, script_path = _write_package(tmp_path)
    apex = SimpleNamespace(apex_hostname="example.com", route_script_id=7)
    script = SimpleNamespace(id=7, script_path=str(script_path))
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [apex_query, script_query]

    service = ScriptExecutionService(extract_apex_domain_fn=lambda _url: "example.com")
    rendered = service.render_site_ai_url(db, url="https://example.com/a")

    assert rendered.html == "<main>Title Body</main>"
    assert rendered.record_keys == ["https://example.com/a"]
