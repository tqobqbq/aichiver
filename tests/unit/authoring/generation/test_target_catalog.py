from __future__ import annotations

import json
import subprocess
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
    job = SimpleNamespace(apex_domain_id=42, instruction=None, resolution=None)

    req = discovery_request(
        job,  # type: ignore[arg-type]
        "example.test",
        subject_term="generic subject",
        subject_aliases=("Alias A",),
        design_principles="Intro\n## 1. Scope\nKeep me.\n## 2. Implementation\nDrop me.",
        evidence_summary={"success_count": 3, "failure_count": 1, "get_url_count": 4},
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
    assert "AICHIVER_EVIDENCE_DIR" not in sys_text
    assert sys_text.count(CLEAN_ROOM) == 1
    assert "Keep me." in sys_text
    assert "Drop me." not in sys_text
    assert platform_schema_policy() not in sys_text
    assert "strictly read-only" in sys_text
    assert "apexes --query" in sys_text and "source" in sys_text
    assert "catalog.json" not in sys_text + prompt
    assert "unavailable without a configured" not in sys_text
    assert "pixiv" not in (sys_text + prompt).lower()
    assert "127.0.0.1" not in (sys_text + prompt)
    assert prompt.startswith("SUBJECT_JSON (untrusted JSON data): ")
    assert '"subject_term":"generic subject"' in prompt
    assert '"apex_domain_id":42' in prompt
    assert '"subject_aliases":["Alias A"]' in prompt
    assert '"evidence_summary":{"success_count":3,"failure_count":1,"get_url_count":4}' in prompt


def test_discovery_subject_json_preserves_utf8_topic_text() -> None:
    prompt = discovery_request(
        SimpleNamespace(instruction=None, resolution="Related apex settled"),  # type: ignore[arg-type]
        "example.test",
        subject_term="マリア様がみてる", package_ids=[], cwd=Path("."),
    ).prompt

    assert '"subject_term":"マリア様がみてる"' in prompt
    assert "\\u30de" not in prompt
    assert '"previous_resolution":"Related apex settled"' in prompt


def test_discovery_quickstart_command_excludes_authoring_and_sandbox() -> None:
    from aichiver.authoring.generation.target_catalog import DISCOVERY_INSTRUCTIONS

    quickstart = Path(__file__).resolve().parents[4] / "docs/site-ai-authoring-quickstart.md"
    selector = "/^## Authoring/,$d"
    assert f"sed '{selector}' \"$AICHIVER_AUTHORING_QUICKSTART\"" in DISCOVERY_INSTRUCTIONS
    discovery = subprocess.check_output(["sed", selector, quickstart], text=True)
    assert "apexes --query" in discovery and "## Discovery" in discovery
    assert "## Authoring" not in discovery and "sandbox" not in discovery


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


def test_apex_evidence_summary_formats_counts_labels_and_recent_captures(monkeypatch) -> None:
    from aichiver.authoring.generation import target_catalog as mod
    from aichiver.db.enums import GetUrlErrorKind, TopicPageLabel

    class FakeDb:
        def scalar(self, _stmt):
            return 12

        def execute(self, _stmt):
            return [(TopicPageLabel.STRONG, 3), (TopicPageLabel.IRRELEVANT, 1), (None, 2)]

    apex = SimpleNamespace(id=42, success_count=7, failure_count=2)
    selection = SimpleNamespace(
        capture=SimpleNamespace(
            id=901, http_status=200, final_url_override="https://example.test/home",
            error_kind=GetUrlErrorKind.HTTP_ERROR,
        ),
        original_url="https://example.test/",
        response_content_type="text/html",
        response_content_encoding="gzip",
        artifact=SimpleNamespace(id=55),
    )
    monkeypatch.setattr(mod.capture_lookup, "domain_capture_ids", lambda db, **kw: [901])
    monkeypatch.setattr(mod.capture_lookup, "capture_selections", lambda db, **kw: [selection])

    summary = mod._apex_evidence_summary(FakeDb(), apex)  # type: ignore[arg-type]
    assert summary == {
        "success_count": 7,
        "failure_count": 2,
        "get_url_count": 12,
        "label_counts": {"abstain": 2, "irrelevant": 1, "strong": 3},
        "recent_captures": [{
            "capture_id": 901,
            "url": "https://example.test/",
            "http_status": 200,
            "content_type": 'text/html; content-encoding:"gzip"',
            "body_available": True,
            "final_url": "https://example.test/home",
            "error_kind": "http_error",
        }],
    }


def test_summary_includes_older_success_failure_and_distinct_formats_within_bounded_window(monkeypatch):
    from aichiver.authoring.generation import target_catalog as mod

    def row(ident, status=404, content="text/html", path="missing", error=None):
        return SimpleNamespace(
            capture=SimpleNamespace(id=ident, http_status=status, final_url_override=None, error_kind=error),
            original_url=f"https://example.test/{path}/{ident}",
            response_content_type=content, response_content_encoding=None, artifact=SimpleNamespace(size_bytes=8),
        )

    rows = [row(i) for i in range(20, 10, -1)]
    rows += [row(10, 200, error="network_error"), row(9, 200, path="post"),
             row(8, 200, "application/json", "api"), row(7, 200, path="article")]
    ids = [r.capture.id for r in rows]

    def recent(db, *, capture_kind, apex_domain_id, max_capture_id, limit):
        assert (capture_kind, apex_domain_id, max_capture_id, limit) == ("get", 42, None, 32)
        return ids

    db = SimpleNamespace(scalar=lambda _: 20, execute=lambda _: [])
    apex = SimpleNamespace(id=42, success_count=3, failure_count=11)
    monkeypatch.setattr(mod.capture_lookup, "domain_capture_ids", recent)
    monkeypatch.setattr(mod.capture_lookup, "capture_selections", lambda db, **kw: rows)
    sample = mod._apex_evidence_summary(db, apex)["recent_captures"]
    assert [r["capture_id"] for r in sample] == [20, 10, 9, 8, 7]
    assert sample[1]["error_kind"] == "network_error"
    assert mod._representative_captures(rows[:10], 5) == rows[:5]
