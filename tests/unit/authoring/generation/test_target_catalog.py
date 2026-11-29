from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path

from aichiver.authoring.generation.prompts import CLEAN_ROOM, platform_schema_policy
from aichiver.authoring.generation.target_catalog import (
    CatalogPackage,
    TargetCatalog,
    TargetCatalogSnapshot,
    discovery_request,
)
from aichiver.authoring.generation.terminal import DiscoveryEnvelope


def test_discovery_prompt_describes_its_decision_contract_and_tools_without_site_answers() -> None:
    job = SimpleNamespace(apex_domain_id=42, review_instruction=None, resolution=None)

    req = discovery_request(
        job,  # type: ignore[arg-type]
        "example.test",
        subject_term="generic subject",
        subject_aliases=("Alias A",),
        design_principles="Injected principles.",
        package_ids=[],
        cwd=Path("."),
    )
    sys_text = req.system_prompt or ""
    prompt = req.prompt

    schema = DiscoveryEnvelope.model_json_schema()
    for action in schema["properties"]["action"]["enum"]:
        assert f'"{action}"' in sys_text
    for field in schema["properties"]:
        assert field in sys_text
    for source in (
        'AICHIVER_AUTHORING_QUICKSTART',
        'AICHIVER_SOURCE_PATHS_JSON',
    ):
        assert source in sys_text
    assert sys_text.count(CLEAN_ROOM) == 1
    assert "Injected principles." in sys_text
    assert platform_schema_policy() not in sys_text
    assert "strictly read-only" in sys_text
    assert "pixiv" not in (sys_text + prompt).lower()
    assert "127.0.0.1" not in (sys_text + prompt)
    assert '"subject_term":"generic subject"' in prompt
    assert '"apex_domain_id":42' in prompt
    assert '"subject_aliases":["Alias A"]' in prompt


def test_discovery_subject_json_preserves_utf8_topic_text() -> None:
    prompt = discovery_request(
        SimpleNamespace(review_instruction=None, resolution="Related apex settled"),  # type: ignore[arg-type]
        "example.test",
        subject_term="マリア様がみてる", package_ids=[], cwd=Path("."),
    ).prompt

    assert '"subject_term":"マリア様がみてる"' in prompt
    assert "\\u30de" not in prompt
    assert '"previous_resolution":"Related apex settled"' in prompt


def test_materialize_links_every_package_export_with_one_catalog_shape(tmp_path: Path) -> None:
    export = tmp_path / "export"
    export.mkdir()
    (export / "router.py").write_text("source", encoding="utf-8")
    job = SimpleNamespace(job_id=9, apex_domain_id=7)
    packages = ((), (CatalogPackage(5, "a" * 40, 2, export, ("main.test", "media.test")),))
    for index, catalog_packages in enumerate(packages):
        workspace = tmp_path / f"catalog-{index}"
        workspace.mkdir()

        TargetCatalog.materialize(
            workspace, job=job, snapshot=TargetCatalogSnapshot("example.test", catalog_packages),  # type: ignore[arg-type]
        )

        payload = json.loads((workspace / "catalog.json").read_text())
        assert payload == {
            "job_id": 9,
            "apex_domain_id": 7,
            "apex_hostname": "example.test",
            "packages": [
                {"package_id": 5, "commit_oid": "a" * 40, "current_bindings": 2,
                 "apex_hostnames": ["main.test", "media.test"], "source": "packages/5/"}
            ][:len(catalog_packages)],
        }
        assert sorted(path.name for path in (workspace / "packages").iterdir()) == ["5"][:len(catalog_packages)]
    assert (tmp_path / "catalog-1" / "packages" / "5" / "router.py").read_text() == "source"
