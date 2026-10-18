from __future__ import annotations

import json
from types import SimpleNamespace
from pathlib import Path

from aichiver.authoring.generation.target_catalog import (
    CatalogPackage,
    TargetCatalog,
    TargetCatalogSnapshot,
    target_prompt,
)


def test_discovery_prompt_describes_read_only_data_plane_without_site_answers() -> None:
    job = SimpleNamespace(review_instruction=None)

    prompt = target_prompt(
        job,  # type: ignore[arg-type]
        "example.test",
        subject_term="generic subject",
    )

    # The model receives concise, executable affordances for every production
    # read path, while no site-specific seed or answer is embedded in the text.
    for fragment in (
        'psql --dbname "$DATABASE_URL"',
        "SELECT or EXPLAIN only",
        'AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL" captures',
        "--apex-domain-id ID --kind all --limit 8",
        "artifact file, offset, and size",
        "Use the evidence tool's export command for raw bodies",
        'AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" list',
        'python3 "$AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" run --route NAME -- COMMAND',
        "AICHIVER_SOURCE_PATHS_JSON",
        "AICHIVER_APPROVED_KNOWLEDGE_ROOT",
        "strictly read-only",
        "released packages perform deterministic extraction without",
        "ordinary observations",
        "only action and reason",
        "Generated package code and all authoring tool calls must not drop, rename or alter",
        '"alembic_version"',
        "when the current turn permits writes",
    ):
        assert fragment in prompt

    assert "pixiv" not in prompt.lower()
    assert "127.0.0.1" not in prompt
    assert "generic subject" in prompt


def test_discovery_subject_json_preserves_utf8_topic_text() -> None:
    prompt = target_prompt(
        SimpleNamespace(review_instruction=None),  # type: ignore[arg-type]
        "example.test",
        subject_term="マリア様がみてる",
    )

    assert '"subject_term":"マリア様がみてる"' in prompt
    assert "\\u30de" not in prompt


def test_materialize_links_every_package_export_with_one_catalog_shape(tmp_path: Path) -> None:
    export = tmp_path / "export"
    export.mkdir()
    (export / "router.py").write_text("source", encoding="utf-8")
    job = SimpleNamespace(job_id=9, apex_domain_id=7)
    packages = ((), (CatalogPackage(5, "a" * 40, 2, export),))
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
                {"package_id": 5, "commit_oid": "a" * 40, "current_bindings": 2, "source": "packages/5/"}
            ][:len(catalog_packages)],
        }
        assert sorted(path.name for path in (workspace / "packages").iterdir()) == ["5"][:len(catalog_packages)]
    assert (tmp_path / "catalog-1" / "packages" / "5" / "router.py").read_text() == "source"
