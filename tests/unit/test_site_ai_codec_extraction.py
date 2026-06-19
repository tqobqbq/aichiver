from pathlib import Path
from types import SimpleNamespace

from webarchiver.site_ai.site_packages import derive_codec_meta
from webarchiver.site_ai.template_tree import induce
from webarchiver.site_ai.template_tree.codec import to_codec_html
from scripts.system.site_script_base import SiteScript


def _shop(i):
    return (f'<html><body><main><div class="product"><h1>Item {i}</h1>'
            f'<p class="price">${10 + i}.00</p></div></main></body></html>')


def _codec_package(tmp_path: Path, *, engine: str) -> Path:
    """A minimal package dir whose codec carries a derived schema + chosen extraction_engine."""
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    t.meta = derive_codec_meta(t, apex_hostname="shop.example")
    t.meta["extraction_engine"] = engine
    pkg = tmp_path / "pkg"
    (pkg / "contracts").mkdir(parents=True)
    (pkg / "contracts" / "codec.html").write_text(to_codec_html(t), encoding="utf-8")
    return pkg


def _script(pkg: Path) -> SiteScript:
    s = SiteScript()
    s.package_dir = str(pkg)
    s.save_useful_information_only = True
    return s


def _capture(html: str, url: str):
    return SimpleNamespace(html=html, text_content=None, raw_bytes=None, final_url=url)


def test_codec_engine_record_view_extracts_via_codec(tmp_path):
    pkg = _codec_package(tmp_path, engine="codec")
    rec = _script(pkg).site_ai_record_view(
        script_id=1, url="https://shop.example/p/99", artifact_id=7,
        capture_result=_capture(_shop(99), "https://shop.example/p/99"),
    )
    assert rec["source_url"] == "https://shop.example/p/99"
    assert rec["h1"] == "Item 99" and rec["price"] == "$109.00"   # record built by the codec engine
    assert rec["artifact_refs"]["useful_payload"]["artifact_id"] == 7


def test_imperative_engine_is_untouched_when_not_codec(tmp_path):
    pkg = _codec_package(tmp_path, engine="imperative")
    s = _script(pkg)
    assert s._uses_codec_engine() is False                       # gate off → legacy path, no codec extraction


def test_codec_structural_assert_replaces_selector_asserts(tmp_path):
    import pytest

    from webarchiver.application.script_execution import ScriptExecutionService
    from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

    pkg = _codec_package(tmp_path, engine="codec")
    svc = ScriptExecutionService.__new__(ScriptExecutionService)   # method uses only its args
    package = SimpleNamespace(package_path=str(pkg))
    svc._assert_codec_structure(package, _shop(5), url="https://shop.example/p/5")   # clean page: no raise
    with pytest.raises(SiteAiAssertionError):                                        # foreign page: structure fail
        svc._assert_codec_structure(package, "<html><body><form><input type='password'></form></body></html>", url="x")


def test_migrate_legacy_package_to_codec(tmp_path):
    import json

    from webarchiver.site_ai.site_packages import load_codec, migrate_package_to_codec

    # a legacy package: template.json only, imperative meta, no extraction_engine
    t = induce([{"html": _shop(i)} for i in range(6)])[0]
    pkg = tmp_path / "legacy"
    (pkg / "contracts").mkdir(parents=True)
    (pkg / "contracts" / "template.json").write_text(json.dumps(t.to_dict()), encoding="utf-8")

    out = migrate_package_to_codec(pkg)
    assert out["extraction_engine"] == "codec"
    migrated = load_codec(pkg)
    assert migrated.meta["extraction_engine"] == "codec"          # now flips to codec extraction
    assert (pkg / "contracts" / "codec.html").exists()            # codec artifact written
    assert "source_url" in migrated.meta["record_schema"]["required_fields"]
