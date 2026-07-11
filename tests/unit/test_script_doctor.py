from __future__ import annotations

from webarchiver.application.script_doctor import build_script_doctor_report
from webarchiver.script_runtime.loader import clear_script_module_cache


def test_script_doctor_reports_valid_script_contract(tmp_path) -> None:
    clear_script_module_cache()
    script = tmp_path / "valid.py"
    script.write_text(
        "capability_policy = {'requested_capabilities': ['requests_fetch']}\n"
        "extraction_schema = {'record_type': 'page'}\n"
        "script_tables = ['pages']\n"
        "def simulate_schema(script_id):\n"
        "    return {'status': 'ok'}\n"
        "def apply_schema(script_id):\n"
        "    return {'status': 'pending'}\n"
        "def capture_url(**kwargs):\n"
        "    return {'capture_kind': 'get', 'capture_id': 1}\n"
        "def analyze_html(script_id, capture_kind, capture_id):\n"
        "    return {'status': 'ok'}\n"
        "def render_view(capture_id):\n"
        "    return '<html></html>'\n"
        "def render_capture(capture_kind, capture_id):\n"
        "    return render_view(capture_id)\n",
        encoding="utf-8",
    )

    report = build_script_doctor_report(str(script))

    assert report["status"] == "valid"
    assert report["checks"]["imports"] is True
    assert report["checks"]["capture_url_present"] is True
    assert report["checks"]["render_view_present"] is True
    assert report["checks"]["render_capture_present"] is True
    assert report["checks"]["capability_policy_present"] is True
    assert report["metadata"]["extraction_schema"] == {"record_type": "page"}
    assert report["contract"]["contract_kind"] == "crawler_script"
    assert report["contract"]["capabilities"]["requested"] == ["requests_fetch"]
    assert report["contract"]["ddl"]["declared_tables"] == ["pages"]
    assert report["contract"]["render"]["primary_hook"] == "render_capture"


def test_script_doctor_reports_import_failure(tmp_path) -> None:
    clear_script_module_cache()
    script = tmp_path / "broken.py"
    script.write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    report = build_script_doctor_report(str(script))

    assert report["status"] == "invalid"
    assert report["checks"]["imports"] is False
    assert report["issues"][0].startswith("script import failed: RuntimeError")


def test_script_doctor_reports_missing_file() -> None:
    report = build_script_doctor_report("/tmp/does-not-exist-webarchiver-script.py")

    assert report["status"] == "invalid"
    assert report["checks"] == {"path_exists": False}
    assert report["issues"] == ["script file does not exist"]
