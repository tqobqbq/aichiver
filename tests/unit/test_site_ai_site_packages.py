import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.site_ai.site_packages import (
    SitePackageError,
    discard_review_package_files,
    load_package_manifest,
    load_template_contract,
    materialize_site_package,
    promote_site_package_files,
    safe_apex_folder,
    site_packages_root,
    staging_packages_root,
)


_TEMPLATE = {
    "page_type": "article",
    "url_patterns": ["/articles/*"],
    "meta": {
        "apex_hostname": "example.com",
        "page_required_selectors": ["main", "article"],
        "record_schema": {
            "record_type": "article",
            "required_fields": ["source_url", "title", "body"],
            "optional_fields": ["hero_image"],
            "key_fields": ["source_url"],
        },
        "semantic_policy": {"useful_data": ["title", "body"], "noise_even_if_variable": ["ads", "previous/next links"]},
    },
    "parts": [
        "<main><article>",
        {"hole": {"field": "title", "kind": "var", "content_kind": "atomic", "presence": 1.0,
                  "field_assert": {"required": True, "allowed_tags": ["h1"]}}},
        {"hole": {"field": "body", "kind": "var", "content_kind": "rich_html", "presence": 1.0,
                  "field_assert": {"required": True, "forbidden_ancestors": ["nav", "footer", "aside", ".ad"]}}},
        "</article></main>",
    ],
}


def _author(tmp_path) -> dict[str, object]:
    draft = tmp_path / "draft"
    draft.mkdir(parents=True, exist_ok=True)
    (draft / "0.py").write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    (draft / "router.py").write_text("def route_url(url):\n    return ''\n", encoding="utf-8")
    (draft / "template.json").write_text(json.dumps(_TEMPLATE), encoding="utf-8")
    return {"scripts": [str(draft / "0.py")], "router": str(draft / "router.py"), "template": str(draft / "template.json")}


def _mock_db(script):
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.return_value = query
    return db


def test_safe_apex_folder_rejects_path_like_values() -> None:
    assert safe_apex_folder("HTTPS://Example.COM:443/path?q=1") == "example.com"


def test_materialize_copies_authored_files_and_dissolves_contract_into_template(tmp_path) -> None:
    authored = _author(tmp_path)
    script = SimpleNamespace(id=42, script_path=authored["scripts"][0])
    db = _mock_db(script)

    result = materialize_site_package(
        db,
        script_id=42,
        scripts=authored["scripts"],
        router_path=authored["router"],
        template_path=authored["template"],
        apex_hostname="Example.COM",
        apex_domain_id=7,
        root=tmp_path / "site_packages",
    )

    package_dir = tmp_path / "site_packages" / "7"
    manifest = load_package_manifest(package_dir)
    contract = load_template_contract(package_dir)

    assert result["package_kind"] == "site_ai_apex_package"
    assert result["script_path"] == str(package_dir / "0.py")
    assert script.script_path == result["script_path"]
    assert manifest.apex_hostname == "example.com"
    assert manifest.status == "staging"
    assert manifest.entrypoints == {"router": "router.py"}
    assert contract.record_schema.record_type == "article"
    assert contract.meta.extraction_engine == "codec"                       # D1: codec is the extractor
    assert set(contract.record_schema.required_fields) >= {"source_url", "title", "body"}   # schema = holes
    assert contract.html_structure_asserts.page_required_selectors == []    # codec literal anchors replace these (§8)
    assert contract.html_structure_asserts.field_asserts["body"].forbidden_ancestors == ["nav", "footer", "aside", ".ad"]
    assert contract.semantic_policy.noise_even_if_variable == ["ads", "previous/next links"]   # authored policy preserved
    assert result["route_scripts"] == [
        {"script_id": 42, "script_path": str(package_dir / "0.py"), "package_relative_path": "0.py"}
    ]
    assert (package_dir / "0.py").exists()
    assert (package_dir / "router.py").exists()
    assert (package_dir / "contracts" / "template.json").exists()
    assert (package_dir / "contracts" / "codec.html").exists()    # §1: the codec.html artifact is persisted
    assert (package_dir / "contracts" / "codec.html").read_text(encoding="utf-8").startswith(
        '<script type="application/webarchiver+codec">'
    )
    assert not (package_dir / "contracts" / "extraction_contract.json").exists()
    assert not (package_dir / "assertions.py").exists()
    assert (package_dir / "scripts" / "migrations.py").exists()
    assert (package_dir / "notes" / "local_notes.md").exists()
    assert (tmp_path / "site_packages" / "global_prompt.md").exists()
    assert (tmp_path / "site_packages" / "global_notes.md").exists()


def test_materialize_rejects_missing_authored_script(tmp_path) -> None:
    authored = _author(tmp_path)
    script = SimpleNamespace(id=43, script_path=authored["scripts"][0])
    db = _mock_db(script)
    with pytest.raises(FileNotFoundError):
        materialize_site_package(
            db,
            script_id=43,
            scripts=[str(tmp_path / "missing.py")],
            router_path=authored["router"],
            template_path=authored["template"],
            apex_hostname="example.org",
            apex_domain_id=8,
            root=tmp_path / "site_packages",
        )


def test_promote_site_package_rejects_symlink_source(monkeypatch, tmp_path) -> None:
    source = tmp_path / "review" / "7"
    source.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (source / "leak.txt").symlink_to(outside)
    package = SimpleNamespace(package_path=str(source), apex_domain_id=7)
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")

    with pytest.raises(SitePackageError, match="symlink"):
        promote_site_package_files(MagicMock(), package=package)


def _materialize_into_staging(tmp_path, *, apex_domain_id: int):
    authored = _author(tmp_path)
    script = SimpleNamespace(id=51, script_path=authored["scripts"][0])
    db = _mock_db(script)
    staging_root = staging_packages_root() / "run-xyz"
    result = materialize_site_package(
        db,
        script_id=51,
        scripts=authored["scripts"],
        router_path=authored["router"],
        template_path=authored["template"],
        apex_hostname="example.com",
        apex_domain_id=apex_domain_id,
        root=staging_root,
    )
    return result, staging_root


def test_staging_root_keeps_production_untouched_and_reject_is_a_true_no_op(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")
    result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9)

    staged_dir = staging_root / "9"
    production_dir = site_packages_root() / "9"
    assert staged_dir.is_dir()
    assert Path(result["folder_path"]) == staged_dir
    assert not production_dir.exists()
    assert not site_packages_root().exists()

    package = SimpleNamespace(package_path=str(staged_dir), apex_domain_id=9)
    assert discard_review_package_files(package=package) is True
    assert not staged_dir.exists()
    assert not production_dir.exists()


def test_promote_copies_staging_into_production(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")
    _result, staging_root = _materialize_into_staging(tmp_path, apex_domain_id=9)
    staged_dir = staging_root / "9"
    package = SimpleNamespace(package_path=str(staged_dir), apex_domain_id=9)
    db = MagicMock()
    db.query.return_value.all.return_value = []

    target = promote_site_package_files(db, package=package)

    assert target == site_packages_root() / "9"
    assert target.is_dir()
    assert (target / "manifest.json").exists()
    assert (target / "contracts" / "template.json").exists()
    assert (target / "contracts" / "codec.html").exists()        # codec.html promotes with the package
    assert package.package_path == str(target)


def test_promote_is_append_only_keeps_prior_numbered_scripts(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")
    # First version (0.py) -> staging -> production.
    _r1, staging1 = _materialize_into_staging(tmp_path, apex_domain_id=9)
    promote_site_package_files(MagicMock(**{"query.return_value.all.return_value": []}), package=SimpleNamespace(package_path=str(staging1 / "9"), apex_domain_id=9))
    production = site_packages_root() / "9"
    assert (production / "0.py").exists()

    # A "change" is a NEW numbered script + a re-pointed router authored into a fresh staging area.
    draft2 = tmp_path / "draft2"
    draft2.mkdir(parents=True, exist_ok=True)
    (draft2 / "1.py").write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 2}\n", encoding="utf-8")
    (draft2 / "router.py").write_text("def route_url(url):\n    return ''  # now points at 1.py\n", encoding="utf-8")
    (draft2 / "template.json").write_text(json.dumps(_TEMPLATE), encoding="utf-8")
    script2 = SimpleNamespace(id=52, script_path=str(draft2 / "1.py"))
    staging2 = staging_packages_root() / "run-2"
    materialize_site_package(
        _mock_db(script2), script_id=52, scripts=[str(draft2 / "1.py")], router_path=str(draft2 / "router.py"),
        template_path=str(draft2 / "template.json"), apex_hostname="example.com", apex_domain_id=9, root=staging2,
    )
    promote_site_package_files(MagicMock(**{"query.return_value.all.return_value": []}), package=SimpleNamespace(package_path=str(staging2 / "9"), apex_domain_id=9))

    # Append-only: both numbered scripts survive in production; router is overwritten (re-pointed).
    assert (production / "0.py").exists()
    assert (production / "1.py").exists()
    assert "points at 1.py" in (production / "router.py").read_text(encoding="utf-8")
