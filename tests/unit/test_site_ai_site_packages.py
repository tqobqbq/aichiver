from types import SimpleNamespace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from webarchiver.site_ai.site_packages import (
    SitePackageError,
    discard_review_package_files,
    load_extraction_contract,
    load_package_manifest,
    materialize_site_package,
    promote_site_package_files,
    safe_apex_folder,
    site_packages_root,
    staging_packages_root,
)


def _generated_spec_payload() -> dict[str, object]:
    return {
        "site_profile": {
            "site_name": "Example",
            "domains": ["example.com"],
            "site_type": "article_site",
            "confidence": 0.9,
        },
        "route_spec": {
            "routes": [
                {
                    "name": "article_detail",
                    "url_patterns": ["/articles/*"],
                    "page_type": "article_detail",
                    "extraction_target": "article",
                }
            ]
        },
        "extraction_spec": {
            "record_type": "article",
            "fields": [
                {"name": "source_url", "field_type": "url", "required": True, "description": "Source URL"},
                {"name": "title", "field_type": "string", "required": True, "description": "Title"},
                {"name": "body", "field_type": "text", "required": True, "description": "Body"},
                {"name": "hero_image", "field_type": "url", "required": False, "description": "Hero image"},
            ],
            "key_fields": ["source_url"],
            "selector_artifacts": [
                {
                    "field": "body",
                    "primary_selector": "article .body",
                    "dom_region": "article",
                    "selector_fingerprint": "body-fingerprint",
                    "confidence_threshold": 0.8,
                }
            ],
        },
        "save_policy": {
            "useful_information": ["title", "full body text", "inline images"],
            "template_noise": ["ads", "previous/next links"],
            "evidence_requirements": ["article body selector"],
            "raw_capture_policy": "structured_only",
        },
        "change_plan": {
            "decision": "generate",
            "reason": "Generate an apex-level article crawler from repeated structured pages.",
            "change_type": "initial_site_package",
            "data_policy": {
                "store_record_view": True,
                "store_body": True,
                "store_artifacts": ["inline images"],
                "use_global_url_table": True,
                "use_global_capture_artifact_path": False,
                "use_custom_tables": False,
                "custom_tables": [],
                "url_storage_strategy": "llm_decides",
            },
            "migration_policy": {"production_data_action": "none", "recrawl_needed": False},
            "assert_policy": {"new_asserts": ["route", "record", "render"], "failure_freeze_scope": "apex"},
            "render_impact": "Render package record_view through the routed numbered script.",
            "rollback_plan": "Reject candidate or route back to the previous numbered script.",
        },
    }


def test_safe_apex_folder_rejects_path_like_values() -> None:
    assert safe_apex_folder("HTTPS://Example.COM:443/path?q=1") == "example.com"


def test_materialize_site_package_writes_contract_manifest_and_render_surface(tmp_path) -> None:
    source = tmp_path / "generated.py"
    source.write_text("def capture_url(**kwargs):\n    return {'record_view': {}}\n", encoding="utf-8")
    script = SimpleNamespace(id=42, script_path=str(source))
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.return_value = query

    result = materialize_site_package(
        db,
        script_id=42,
        source_script_path=str(source),
        apex_hostname="Example.COM",
        apex_domain_id=7,
        generated_spec=_generated_spec_payload(),
        root=tmp_path / "site_packages",
    )

    package_dir = tmp_path / "site_packages" / "7"
    manifest = load_package_manifest(package_dir)
    contract = load_extraction_contract(package_dir)

    assert result["package_kind"] == "site_ai_apex_package"
    assert result["script_path"] == str(package_dir / "0.py")
    assert script.script_path == result["script_path"]
    assert manifest.apex_hostname == "example.com"
    assert manifest.status == "staging"
    assert manifest.storage_policy.store_record_view is True
    assert manifest.storage_policy.store_body is True
    assert manifest.storage_policy.store_artifacts == ["inline images"]
    assert manifest.storage_policy.use_global_capture_artifact_path is False
    assert manifest.review_policy["production_finalize_threshold"] == 10
    assert manifest.review_policy["production_review_mode"] == "single_finalize_gate"
    assert manifest.autonomy.allowed_network_hosts == []
    assert contract.record_schema.record_type == "article"
    assert contract.routes[0].extractor == "0.py"
    assert result["route_scripts"] == [
        {
            "script_id": 42,
            "script_path": str(package_dir / "0.py"),
            "package_relative_path": "0.py",
        }
    ]
    assert contract.semantic_policy.noise_even_if_variable == ["ads", "previous/next links"]
    assert contract.html_structure_asserts.field_asserts["body"].forbidden_ancestors == [
        "nav",
        "footer",
        "aside",
        ".ad",
        ".recommend",
        ".pagination",
    ]
    assert "render" not in manifest.entrypoints
    assert (package_dir / "0.py").exists()
    assert (package_dir / "assertions.py").exists()
    assert (package_dir / "scripts" / "migrations.py").exists()
    assert (package_dir / "scripts" / "autonomous_daemon.py").exists()
    assert (package_dir / "change_plan.json").exists()
    assert (package_dir / "change_log.jsonl").read_text(encoding="utf-8").strip()
    assert (package_dir / "notes" / "local_notes.md").exists()
    assert (tmp_path / "site_packages" / "global_prompt.md").exists()
    assert (tmp_path / "site_packages" / "global_notes.md").exists()
    assert db.flush.call_count == 1


def test_materialize_site_package_respects_llm_body_storage_decision(tmp_path) -> None:
    source = tmp_path / "generated.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    script = SimpleNamespace(id=43, script_path=str(source))
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.return_value = query
    spec = _generated_spec_payload()
    change_plan = spec["change_plan"]
    assert isinstance(change_plan, dict)
    data_policy = change_plan["data_policy"]
    assert isinstance(data_policy, dict)
    data_policy["store_body"] = False
    data_policy["store_artifacts"] = []

    materialize_site_package(
        db,
        script_id=43,
        source_script_path=str(source),
        apex_hostname="example.org",
        apex_domain_id=8,
        generated_spec=spec,
        root=tmp_path / "site_packages",
    )

    manifest = load_package_manifest(tmp_path / "site_packages" / "8")
    assert manifest.storage_policy.store_record_view is True
    assert manifest.storage_policy.store_body is False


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
    source = tmp_path / "generated.py"
    source.write_text("def capture_url(**kwargs):\n    return {'record_view': {}}\n", encoding="utf-8")
    script = SimpleNamespace(id=51, script_path=str(source))
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.return_value = query
    staging_root = staging_packages_root() / "run-xyz"
    result = materialize_site_package(
        db,
        script_id=51,
        source_script_path=str(source),
        apex_hostname="example.com",
        apex_domain_id=apex_domain_id,
        generated_spec=_generated_spec_payload(),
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
    # Production is never written before human approval.
    assert not production_dir.exists()
    assert not site_packages_root().exists()

    # Reject removes the staged candidate entirely (revert is a true no-op on production).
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
    db.query.return_value.all.return_value = []  # _rewrite_script_paths_under iterates scripts

    target = promote_site_package_files(db, package=package)

    assert target == site_packages_root() / "9"
    assert target.is_dir()
    assert (target / "manifest.json").exists()
    assert package.package_path == str(target)
