from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from webarchiver.site_ai import agent_reference as agent_reference_module
from webarchiver.site_ai.agent_reference import (
    REFERENCE_MANIFEST_FILE,
    REFERENCE_PROFILE,
    build_agent_reference_tree,
    list_reference_files,
    read_reference_file,
    search_reference_files,
    validate_agent_reference_tree,
)
from webarchiver.site_ai.path_safety import PathSafetyError

_MODEL_HIDDEN_RUNTIME_FILES = (
    "src/webarchiver/site_ai/agent_reference.py",
    "src/webarchiver/ai/authoring_lock_guard.py",
    "src/webarchiver/site_ai/agent_codex.py",
    "src/webarchiver/site_ai/agent_generation.py",
    "src/webarchiver/site_ai/agent_prompts.py",
    "src/webarchiver/site_ai/agent_supervisor.py",
    "src/webarchiver/site_ai/agent_workflow_adapter.py",
    "src/webarchiver/site_ai/authoring_tool_broker.py",
    "src/webarchiver/site_ai/authoring_tool_contract.py",
    "src/webarchiver/site_ai/candidate_visibility.py",
    "src/webarchiver/site_ai/generation_guide.py",
    "src/webarchiver/site_ai/model_visibility.py",
    "src/webarchiver/site_ai/preflight.py",
    "src/webarchiver/site_ai/semantic_validation.py",
    "src/webarchiver/site_ai/tool_catalog.py",
)

_HOST_ONLY_ORACLE_FILES = (
    "src/webarchiver/site_ai/acceptance_source_set.py",
    "src/webarchiver/site_ai/acceptance_source_snapshot.py",
    "src/webarchiver/site_ai/admitted_run_receipt.py",
    "src/webarchiver/site_ai/authoring_audit_contract.py",
    "src/webarchiver/site_ai/candidate_review_isolation.py",
    "src/webarchiver/site_ai/disposable_acceptance.py",
    "src/webarchiver/site_ai/failed_draft_review.py",
    "src/webarchiver/site_ai/host_validation_qualification.py",
    "src/webarchiver/site_ai/knowledge_review.py",
    "src/webarchiver/site_ai/production_acceptance_oracle.py",
    "src/webarchiver/site_ai/production_disposable_acceptance.py",
    "src/webarchiver/site_ai/production_disposable_fixture.py",
    "src/webarchiver/site_ai/production_disposable_guardian.py",
    "src/webarchiver/site_ai/production_trial_readback.py",
    "src/webarchiver/site_ai/production_trial_evidence.py",
    "src/webarchiver/site_ai/refused_draft_review.py",
    "src/webarchiver/site_ai/report_bound_knowledge_inspection.py",
    "src/webarchiver/site_ai/report_bound_validation_feedback.py",
    "src/webarchiver/site_ai/resolver_boundary.py",
    "src/webarchiver/site_ai/safe_report_projection.py",
)
_HOST_ONLY_ORACLE_SENTINEL = (
    "PIXIV マリア様がみてる 127.0.0.1:20171 "
    "QUALIFICATION_EXACT_THREE_URLS ACCEPTANCE_ORACLE_SENTINEL"
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _fake_source(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    files = {
        "README.md": "# Project\n",
        "Makefile": "test:\n\tpytest\n",
        "pyproject.toml": "[project]\nname='example'\n",
        "docs/architecture.md": "architecture\n",
        "docs/requirements-and-framework.md": "authoritative fresh requirements\n",
        "docs/script-authoring.md": "fresh package authoring\n",
        "docs/site-ai-package-storage-simplification-plan.md": (
            "fresh package design\n"
        ),
        "src/webarchiver/site_ai/agent_prompts.py": (
            "AUTONOMOUS_BUILD_PROMPT = 'fresh'\n\n"
            "def build_autonomous_prompt():\n"
            "    return AUTONOMOUS_BUILD_PROMPT\n"
        ),
        "src/webarchiver/site_ai/db_broker.py": (
            "class SqlPolicy:\n"
            "    pass\n\n"
            "class InvocationDbBroker:\n"
            "    pass\n\n"
            "class BrokeredTransaction:\n"
            "    pass\n"
        ),
        "src/webarchiver/site_ai/generation_guide.py": (
            "GENERATION_GUIDE_VERSION = 'fresh-v1'\n\n"
            "def read_generation_guide():\n"
            "    return GENERATION_GUIDE_VERSION\n"
        ),
        "src/webarchiver/site_ai/invocation_child.py": (
            "class DatabaseResult:\n"
            "    pass\n\n"
            "class DatabaseClient:\n"
            "    pass\n\n"
            "class InvocationContext:\n"
            "    pass\n"
        ),
        "src/webarchiver/site_ai/invocation_supervisor.py": (
            "class LinuxInvocationSupervisor:\n"
            "    pass\n\n"
            "class BrokerInvocationContextFactory:\n"
            "    pass\n"
        ),
        "src/webarchiver/site_ai/lifecycle_contract.py": (
            "ROUTER_PATH = 'router.py'\n"
            "LIFECYCLE_PATH = 'lifecycle.py'\n\n"
            "def parse_package_contract(tree):\n"
            "    return tree\n"
        ),
        "src/webarchiver/site_ai/lifecycle_executor.py": (
            "class InvocationContext:\n"
            "    pass\n\n"
            "def validate_lifecycle():\n"
            "    return None\n\n"
            "def execute_accepted_prepare():\n"
            "    return None\n"
        ),
        "src/webarchiver/site_ai/router_runtime.py": (
            "class RouterExecutor:\n" "    pass\n"
        ),
        "src/webarchiver/site_ai/trial_evidence_manifest.py": (
            "class TrialEvidenceManifest:\n"
            "    pass\n\n"
            "def parse_trial_evidence_manifest(value, *, entry_count=None):\n"
            "    return value\n"
        ),
        "src/webarchiver/site_ai/tool_catalog.py": (
            "TOOL_MARKER = 'NeedleLiteral'\n"
            "def site_ai_tool_definitions():\n"
            "    return 'NeedleLiteral'\n"
        ),
        "src/webarchiver/core.py": (
            "FIRST = 'NeedleLiteral'\n" "SECOND = 'safe'\n" "THIRD = 'NeedleLiteral'\n"
        ),
        # This simulates an untracked working-tree source file. The snapshot
        # must use the physical tree rather than Git's index or HEAD.
        "src/webarchiver/untracked_runtime.py": "UNTRACKED = True\n",
        "migrations/env.py": "def migrate():\n    return None\n",
        "migrations/script.py.mako": "revision = ${repr(up_revision)}\n",
        "frontend/src/App.tsx": "export const App = () => <main />\n",
        "frontend/package.json": '{"name":"frontend"}\n',
        "config/url-filter-policy.json": '{"version":"safe"}\n',
    }
    for relative, content in files.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return source


def _excluded_residue(source: Path) -> None:
    files = {
        ".git/HEAD": "prior-commit",
        ".artifacts/site-ai-codex-eval/prior.json": "prior-answer",
        ".env": "TOKEN=private",
        "AGENTS.md": "injected root instruction",
        "config/topic-profile.json": "target-topic-private",
        "docs/script-runtime-capabilities.md": "legacy capability contract",
        "docs/script-runtime.md": "legacy runtime contract",
        "scripts/benchmark_site_ai_codex.py": "target-topic-private",
        "scripts/dev_live_smoke.py": "private-site-answer",
        "scripts/project_site_ai_report.py": "safe report oracle",
        "scripts/site_packages/knowledge/index.md": "prior-global-note",
        "tests/unit/test_private.py": "private-proxy-endpoint",
        "src/webarchiver/AGENTS.override.md": "injected nested instruction",
        "src/webarchiver/__pycache__/core.pyc": "runtime residue",
        "src/webarchiver/g2_benchmarks/url_wpt.py": "private-proxy-endpoint",
        "src/webarchiver/site_ai/codec_benchmark.py": "evaluation answer",
        **{
            relative: f"HOST_CONTROL = 'hidden-host-control:{index}'\n"
            for index, relative in enumerate(_MODEL_HIDDEN_RUNTIME_FILES)
        },
        "src/webarchiver/site_ai/authoring_audit_contract.py": (
            "host-only authoring budget audit"
        ),
        "src/webarchiver/site_ai/admitted_run_receipt.py": (
            "real-generation report admission oracle"
        ),
        "src/webarchiver/site_ai/candidate_review_isolation.py": "report acceptance oracle",
        "src/webarchiver/site_ai/failed_draft_review.py": "failed draft read oracle",
        "src/webarchiver/site_ai/knowledge_review.py": "knowledge promotion oracle",
        "src/webarchiver/site_ai/refused_draft_review.py": "refused draft read oracle",
        "src/webarchiver/site_ai/report_bound_knowledge_inspection.py": (
            "report-bound knowledge oracle"
        ),
        "src/webarchiver/site_ai/report_bound_validation_feedback.py": (
            "report-bound validation feedback oracle"
        ),
        "src/webarchiver/site_ai/safe_report_projection.py": "safe report oracle",
        "scripts/inspect_site_ai_report_knowledge.py": "report knowledge oracle",
        "src/webarchiver/application/generated_benchmarks.py": "evaluation answer",
        "frontend/src/test/apiClient.test.ts": "evaluation answer",
        "frontend/src/App.test.tsx": "evaluation answer",
        **{
            relative: _HOST_ONLY_ORACLE_SENTINEL for relative in _HOST_ONLY_ORACLE_FILES
        },
    }
    for relative, content in files.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _build_fake_snapshot(tmp_path: Path) -> tuple[Path, Path, dict[str, object]]:
    source = _fake_source(tmp_path)
    snapshot = tmp_path / "snapshot"
    result = build_agent_reference_tree(source, snapshot)
    return source, snapshot, result


def test_production_snapshot_is_positive_scoped_stable_and_manifested(
    tmp_path: Path,
) -> None:
    assert REFERENCE_PROFILE == "webarchiver-site-ai-production-source-snapshot-v55"
    source = _fake_source(tmp_path)
    _excluded_residue(source)

    first = build_agent_reference_tree(source, tmp_path / "reference-1")
    second = build_agent_reference_tree(source, tmp_path / "reference-2")

    assert first["profile"] == REFERENCE_PROFILE
    assert first["sha256"] == second["sha256"]
    assert first["manifest_sha256"] == second["manifest_sha256"]
    assert first["files"] == second["files"]
    paths = {str(row["path"]) for row in first["files"]}
    assert {
        "AGENT_REFERENCE.md",
        REFERENCE_MANIFEST_FILE,
        "docs/requirements-and-framework.md",
        "docs/script-authoring.md",
        "docs/site-ai-package-storage-simplification-plan.md",
        "frontend/src/App.tsx",
        "migrations/env.py",
        "migrations/script.py.mako",
        "src/webarchiver/core.py",
        "src/webarchiver/site_ai/agent_prompts.py",
        "src/webarchiver/site_ai/db_broker.py",
        "src/webarchiver/site_ai/generation_guide.py",
        "src/webarchiver/site_ai/invocation_child.py",
        "src/webarchiver/site_ai/invocation_supervisor.py",
        "src/webarchiver/site_ai/lifecycle_contract.py",
        "src/webarchiver/site_ai/lifecycle_executor.py",
        "src/webarchiver/site_ai/router_runtime.py",
        "src/webarchiver/site_ai/tool_catalog.py",
        "src/webarchiver/site_ai/trial_evidence_manifest.py",
        "src/webarchiver/untracked_runtime.py",
    } <= paths
    assert set(_MODEL_HIDDEN_RUNTIME_FILES) <= paths
    assert set(_HOST_ONLY_ORACLE_FILES).isdisjoint(paths)
    for forbidden in (
        ".git",
        ".artifacts",
        ".env",
        "AGENTS",
        "benchmark",
        "g2_benchmarks",
        "site_packages",
        "tests/",
        "topic-profile",
        "__pycache__",
    ):
        assert not any(forbidden.casefold() in path.casefold() for path in paths)

    root = Path(str(first["root"]))
    manifest_bytes = (root / REFERENCE_MANIFEST_FILE).read_bytes()
    manifest = json.loads(manifest_bytes)
    assert manifest["aggregate_sha256"] == first["sha256"]
    assert manifest["file_count"] == first["content_file_count"]
    assert REFERENCE_MANIFEST_FILE not in {
        str(row["path"]) for row in manifest["files"]
    }
    assert str(source) not in manifest_bytes.decode("utf-8")
    readme = (root / "AGENT_REFERENCE.md").read_text(encoding="utf-8")
    assert str(source) not in readme
    assert "repository import layout" in readme
    assert "snapshot integrity index is not a package manifest" in readme
    assert all(
        stat.S_IMODE((root / str(row["path"])).stat().st_mode) & 0o222 == 0
        for row in first["files"]
    )

    validated = validate_agent_reference_tree(
        root,
        expected_sha256=str(first["sha256"]),
    )
    assert validated["status"] == "ok"
    assert validated["profile"] == REFERENCE_PROFILE
    assert validated["file_count"] == first["file_count"]
    assert validated["sha256"] == first["sha256"]


def test_signed_host_control_runtime_files_are_absent_from_model_tools(
    tmp_path: Path,
) -> None:
    source = _fake_source(tmp_path)
    _excluded_residue(source)
    result = build_agent_reference_tree(source, tmp_path / "reference")
    root = Path(str(result["root"]))
    physical_paths = {str(row["path"]) for row in result["files"]}

    assert set(_MODEL_HIDDEN_RUNTIME_FILES) <= physical_paths
    root_listing = list_reference_files(
        root,
        expected_sha256=str(result["sha256"]),
    )
    assert root_listing["items"] == []
    assert root_listing["total"] == (
        int(result["content_file_count"]) - len(_MODEL_HIDDEN_RUNTIME_FILES)
    )
    site_ai_listing = list_reference_files(
        root,
        expected_sha256=str(result["sha256"]),
        prefix="src/webarchiver/site_ai",
        limit=200,
    )
    listed_paths = {str(item["path"]) for item in site_ai_listing["items"]}
    assert set(_MODEL_HIDDEN_RUNTIME_FILES).isdisjoint(listed_paths)

    hidden_search = search_reference_files(
        root,
        expected_sha256=str(result["sha256"]),
        query="hidden-host-control",
    )
    assert hidden_search["total"] == 0
    assert hidden_search["items"] == []
    assert hidden_search["scanned_file_count"] == root_listing["total"]

    for relative in (*_MODEL_HIDDEN_RUNTIME_FILES, REFERENCE_MANIFEST_FILE):
        with pytest.raises(FileNotFoundError):
            read_reference_file(
                root,
                expected_sha256=str(result["sha256"]),
                path=relative,
            )
        with pytest.raises(FileNotFoundError):
            list_reference_files(
                root,
                expected_sha256=str(result["sha256"]),
                prefix=relative,
            )
        with pytest.raises(FileNotFoundError):
            search_reference_files(
                root,
                expected_sha256=str(result["sha256"]),
                query="hidden-host-control",
                prefix=relative,
            )


def test_host_only_oracles_are_physically_absent_and_unaddressable(
    tmp_path: Path,
) -> None:
    source = _fake_source(tmp_path)
    _excluded_residue(source)
    result = build_agent_reference_tree(source, tmp_path / "reference")
    root = Path(str(result["root"]))
    physical_paths = {str(row["path"]) for row in result["files"]}

    assert set(_HOST_ONLY_ORACLE_FILES).isdisjoint(physical_paths)
    for relative in _HOST_ONLY_ORACLE_FILES:
        with pytest.raises(FileNotFoundError):
            read_reference_file(
                root,
                expected_sha256=str(result["sha256"]),
                path=relative,
            )
        with pytest.raises(FileNotFoundError):
            list_reference_files(
                root,
                expected_sha256=str(result["sha256"]),
                prefix=relative,
            )
        with pytest.raises(FileNotFoundError):
            search_reference_files(
                root,
                expected_sha256=str(result["sha256"]),
                query="ACCEPTANCE_ORACLE_SENTINEL",
                prefix=relative,
            )

    global_search = search_reference_files(
        root,
        expected_sha256=str(result["sha256"]),
        query="ACCEPTANCE_ORACLE_SENTINEL",
    )
    assert global_search["total"] == 0
    assert global_search["items"] == []


def test_real_working_tree_snapshot_contains_current_production_code_only(
    tmp_path: Path,
) -> None:
    result = build_agent_reference_tree(_repo_root(), tmp_path / "reference")
    paths = {str(row["path"]) for row in result["files"]}

    assert "src/webarchiver/site_ai/codex_tool_guard.py" in paths
    assert "src/webarchiver/site_ai/tool_draft_files.py" in paths
    assert "src/webarchiver/site_ai/agent_reference.py" in paths
    assert "src/webarchiver/site_ai/db_broker.py" in paths
    assert "src/webarchiver/site_ai/invocation_child.py" in paths
    assert "src/webarchiver/site_ai/invocation_supervisor.py" in paths
    assert "src/webarchiver/site_ai/lifecycle_contract.py" in paths
    assert "src/webarchiver/site_ai/lifecycle_executor.py" in paths
    assert "src/webarchiver/site_ai/router_runtime.py" in paths
    assert "src/webarchiver/site_ai/trial_evidence_manifest.py" in paths
    assert set(_MODEL_HIDDEN_RUNTIME_FILES) <= paths
    assert set(_HOST_ONLY_ORACLE_FILES).isdisjoint(paths)
    assert "src/webarchiver/site_ai/review_assets.py" in paths
    assert "docs/requirements-and-framework.md" in paths
    assert "docs/site-ai-package-storage-simplification-plan.md" in paths
    assert "scripts/benchmark_site_ai_codex.py" not in paths
    assert "scripts/dev_live_smoke.py" not in paths
    assert "scripts/inspect_site_ai_report_knowledge.py" not in paths
    assert "scripts/project_site_ai_report.py" not in paths
    assert "docs/script-runtime.md" not in paths
    assert "docs/script-runtime-capabilities.md" not in paths
    assert "config/topic-profile.json" not in paths
    assert not any(path.startswith("tests/") for path in paths)
    assert not any("/test/" in path.casefold() for path in paths)
    assert not any(".test." in path.casefold() for path in paths)
    assert not any("benchmark" in path.casefold() for path in paths)
    root = Path(str(result["root"]))
    root_listing = list_reference_files(
        root,
        expected_sha256=str(result["sha256"]),
    )
    assert root_listing["total"] == (
        int(result["content_file_count"]) - len(_MODEL_HIDDEN_RUNTIME_FILES)
    )
    model_site_ai_paths = {
        str(item["path"])
        for item in list_reference_files(
            root,
            expected_sha256=str(result["sha256"]),
            prefix="src/webarchiver/site_ai",
            limit=200,
        )["items"]
    }
    assert set(_MODEL_HIDDEN_RUNTIME_FILES).isdisjoint(model_site_ai_paths)
    for relative in _MODEL_HIDDEN_RUNTIME_FILES:
        with pytest.raises(FileNotFoundError):
            read_reference_file(
                root,
                expected_sha256=str(result["sha256"]),
                path=relative,
            )
    for hidden_literal in (
        "authoring_tool_budget_exhausted",
        "authoring_uncached_token_limit",
        "webarchiver-site-ai-candidate-visibility-attestation-v1",
        "webarchiver-site-ai-refused-draft-read-v1",
        "refused-draft read capability",
        "SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS",
        "mcp__codex_apps__",
        "read-only Apps",
        "Web Search/Apps",
    ):
        hidden_search = search_reference_files(
            root,
            expected_sha256=str(result["sha256"]),
            query=hidden_literal,
        )
        assert hidden_search["total"] == 0
        assert hidden_search["items"] == []
    visible_text = "\n".join(
        (root / str(row["path"])).read_text(encoding="utf-8") for row in result["files"]
    ).casefold()
    for forbidden in (
        "pixiv",
        "マリア様がみてる",
        "127.0.0.1:20171",
        "20171",
        "172.27.176.1",
        "10808",
        "registered_plan_probe",
        "qualification_plan_probe",
        "qualification requires three",
        "productionqualificationcontroller",
        "qualification_exact_three_urls",
    ):
        assert forbidden.casefold() not in visible_text


@pytest.mark.parametrize(
    "relative",
    (
        *_HOST_ONLY_ORACLE_FILES,
        "scripts/inspect_site_ai_report_knowledge.py",
        "scripts/project_site_ai_report.py",
    ),
)
def test_host_only_review_and_authoring_audit_sources_are_outside_the_snapshot_profile(
    relative: str,
) -> None:
    assert agent_reference_module._source_relative_allowed(Path(relative)) is False


@pytest.mark.parametrize("relative", _MODEL_HIDDEN_RUNTIME_FILES)
def test_model_hidden_host_control_sources_remain_in_signed_runtime(
    relative: str,
) -> None:
    assert agent_reference_module._source_relative_allowed(Path(relative)) is True


def test_generation_knowledge_backend_remains_in_the_snapshot_profile() -> None:
    assert (
        agent_reference_module._source_relative_allowed(
            Path("src/webarchiver/site_ai/review_assets.py")
        )
        is True
    )


@pytest.mark.parametrize("mutation", ("edit", "delete", "add", "manifest"))
def test_snapshot_validation_detects_every_tree_mutation(
    tmp_path: Path,
    mutation: str,
) -> None:
    _source, root, result = _build_fake_snapshot(tmp_path)
    core = root / "src/webarchiver/core.py"
    if mutation == "edit":
        core.chmod(0o644)
        core.write_text("changed\n", encoding="utf-8")
    elif mutation == "delete":
        core.unlink()
    elif mutation == "add":
        (root / "src/webarchiver/extra.py").write_text("extra\n", encoding="utf-8")
    else:
        manifest = root / REFERENCE_MANIFEST_FILE
        manifest.chmod(0o644)
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        payload["aggregate_sha256"] = "0" * 64
        manifest.write_text(
            json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            + "\n",
            encoding="utf-8",
        )

    with pytest.raises((ValueError, PathSafetyError)):
        validate_agent_reference_tree(root, expected_sha256=str(result["sha256"]))


def test_reference_apis_keep_the_prevalidated_digest_after_tree_replacement(
    tmp_path: Path,
) -> None:
    _source, root, first = _build_fake_snapshot(tmp_path / "first")
    replacement_source = _fake_source(tmp_path / "second")
    (replacement_source / "src/webarchiver/core.py").write_text(
        "REPLACED = 'different self-consistent snapshot'\n",
        encoding="utf-8",
    )
    replacement = tmp_path / "replacement"
    second = build_agent_reference_tree(replacement_source, replacement)
    assert second["sha256"] != first["sha256"]

    root.rename(tmp_path / "superseded")
    replacement.rename(root)
    assert validate_agent_reference_tree(root)["sha256"] == second["sha256"]

    expected = str(first["sha256"])
    with pytest.raises(ValueError, match="aggregate digest does not match"):
        list_reference_files(root, expected_sha256=expected)
    with pytest.raises(ValueError, match="aggregate digest does not match"):
        read_reference_file(
            root,
            expected_sha256=expected,
            path="src/webarchiver/core.py",
        )
    with pytest.raises(ValueError, match="aggregate digest does not match"):
        search_reference_files(
            root,
            expected_sha256=expected,
            query="REPLACED",
        )


def test_reference_read_rechecks_the_file_after_whole_tree_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _source, root, first = _build_fake_snapshot(tmp_path / "first")
    replacement_source = _fake_source(tmp_path / "second")
    (replacement_source / "src/webarchiver/core.py").write_text(
        "REPLACED = 'post-validation swap'\n",
        encoding="utf-8",
    )
    replacement = tmp_path / "replacement"
    build_agent_reference_tree(replacement_source, replacement)
    real_load = agent_reference_module._load_and_validate_snapshot
    swapped = False

    def validate_then_swap(*args: object, **kwargs: object) -> dict[str, object]:
        nonlocal swapped
        snapshot = real_load(*args, **kwargs)  # type: ignore[arg-type]
        if not swapped:
            root.rename(tmp_path / "superseded")
            replacement.rename(root)
            swapped = True
        return snapshot

    monkeypatch.setattr(
        agent_reference_module,
        "_load_and_validate_snapshot",
        validate_then_swap,
    )

    with pytest.raises(ValueError, match="changed after snapshot validation"):
        read_reference_file(
            root,
            expected_sha256=str(first["sha256"]),
            path="src/webarchiver/core.py",
        )


def test_snapshot_rejects_nonempty_destination_symlinks_and_special_files(
    tmp_path: Path,
) -> None:
    source = _fake_source(tmp_path)
    destination = tmp_path / "nonempty"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="not empty"):
        build_agent_reference_tree(source, destination)

    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = True\n", encoding="utf-8")
    symlink_source = _fake_source(tmp_path / "symlink-case")
    (symlink_source / "src/webarchiver/escape.py").symlink_to(outside)
    with pytest.raises(PathSafetyError, match="symlink"):
        build_agent_reference_tree(symlink_source, tmp_path / "symlink-reference")

    if hasattr(os, "mkfifo"):
        special_source = _fake_source(tmp_path / "special-case")
        os.mkfifo(special_source / "src/webarchiver/runtime.pipe")
        with pytest.raises(PathSafetyError, match="special"):
            build_agent_reference_tree(
                special_source,
                tmp_path / "special-reference",
            )


def test_snapshot_rejects_forbidden_literals_and_credential_material(
    tmp_path: Path,
) -> None:
    marker = "private-proxy-endpoint"
    source = _fake_source(tmp_path / "literal-case")
    (source / "src/webarchiver/core.py").write_text(marker, encoding="utf-8")
    with pytest.raises(ValueError, match="forbidden literal") as caught:
        build_agent_reference_tree(
            source,
            tmp_path / "literal-reference",
            forbidden_literals=(marker,),
        )
    assert marker not in str(caught.value)

    credential_source = _fake_source(tmp_path / "credential-case")
    (credential_source / "src/webarchiver/core.py").write_text(
        "TOKEN = 'sk-AAAAAAAAAAAAAAAAAAAAAAAA'\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="credential material"):
        build_agent_reference_tree(
            credential_source,
            tmp_path / "credential-reference",
        )


def test_snapshot_validation_rechecks_forbidden_literals(
    tmp_path: Path,
) -> None:
    _source, root, result = _build_fake_snapshot(tmp_path)

    with pytest.raises(ValueError, match="forbidden literal") as caught:
        validate_agent_reference_tree(
            root,
            expected_sha256=str(result["sha256"]),
            forbidden_literals=("NeedleLiteral",),
        )
    assert "NeedleLiteral" not in str(caught.value)


def test_reference_list_read_and_symbol_projection_cover_snapshot_files(
    tmp_path: Path,
) -> None:
    _source, root, _result = _build_fake_snapshot(tmp_path)

    first = list_reference_files(root, prefix="src/webarchiver", limit=2, offset=0)
    second = list_reference_files(
        root,
        prefix="src/webarchiver",
        limit=2,
        offset=int(first["next_offset"]),
    )
    assert len(first["items"]) == 2
    assert all(
        str(item["path"]).startswith("src/webarchiver/") for item in first["items"]
    )
    assert all(len(str(item["sha256"])) == 64 for item in first["items"])
    assert second["offset"] == 2
    assert str(root) not in json.dumps([first, second])

    root_listing = list_reference_files(root, limit=1)
    workflow = root_listing["reference_workflow"]
    assert root_listing["items"] == []
    assert workflow["profile"] == REFERENCE_PROFILE
    assert workflow["strategy"] == "progressive"
    assert workflow["source_snapshot_available"] is True
    assert workflow["literal_search_available"] is True
    assert "complete clean-room production source snapshot" in workflow["instruction"]
    assert "prompt and tool schemas are already injected" in workflow["instruction"]
    assert "do not reread their source" in workflow["instruction"]
    assert (
        "Broad requirements and design plans are last-resort references, not entrypoints"
        in workflow["instruction"]
    )
    assert "read only the returned top-level Python symbol" in workflow["instruction"]
    assert "router.py:run" in workflow["instruction"]
    assert "lifecycle.py:LIMITS/prepare/trial" in workflow["instruction"]
    entrypoint_paths = {str(item["path"]) for item in workflow["entrypoints"]}
    assert entrypoint_paths == {
        "src/webarchiver/site_ai/db_broker.py",
        "src/webarchiver/site_ai/invocation_child.py",
        "src/webarchiver/site_ai/invocation_supervisor.py",
        "src/webarchiver/site_ai/lifecycle_contract.py",
        "src/webarchiver/site_ai/lifecycle_executor.py",
        "src/webarchiver/site_ai/router_runtime.py",
    }
    page = read_reference_file(
        root,
        path="src/webarchiver/core.py",
        offset=8,
        max_chars=13,
    )
    assert page["path"] == "src/webarchiver/core.py"
    assert page["text"] == "'NeedleLitera"
    assert str(root) not in json.dumps(page)

    assignment = read_reference_file(
        root,
        path="src/webarchiver/site_ai/lifecycle_contract.py",
        symbol="ROUTER_PATH",
    )
    context_class = read_reference_file(
        root,
        path="src/webarchiver/site_ai/invocation_child.py",
        symbol="InvocationContext",
    )
    contract_function = read_reference_file(
        root,
        path="src/webarchiver/site_ai/lifecycle_contract.py",
        symbol="parse_package_contract",
    )
    assert assignment["text"] == "ROUTER_PATH = 'router.py'"
    assert context_class["text"].startswith("class InvocationContext")
    assert contract_function["text"].startswith("def parse_package_contract")

    with pytest.raises(ValueError, match="ASCII Python identifier"):
        read_reference_file(
            root,
            path="src/webarchiver/site_ai/lifecycle_contract.py",
            symbol="parse_package_contract()",
        )


def test_bounded_literal_search_returns_only_locations_and_paginates(
    tmp_path: Path,
) -> None:
    _source, root, _result = _build_fake_snapshot(tmp_path)

    first = search_reference_files(
        root,
        query="NeedleLiteral",
        prefix="src/webarchiver",
        limit=2,
    )
    assert first["total"] == 2
    assert first["matched_file_count"] == 1
    assert first["items"] == [
        {
            "path": "src/webarchiver/core.py",
            "line": 1,
            "column": 10,
            "symbol": "FIRST",
        },
        {
            "path": "src/webarchiver/core.py",
            "line": 3,
            "column": 10,
            "symbol": "THIRD",
        },
    ]
    assert first["next_offset"] is None
    assert all(
        set(item) == {"path", "line", "column", "symbol"} for item in first["items"]
    )
    assert str(root) not in json.dumps(first)

    with pytest.raises(ValueError, match="2 to"):
        search_reference_files(root, query="x")
    with pytest.raises(ValueError, match="2 to"):
        search_reference_files(root, query="x" * 257)


def test_reference_search_returns_only_directly_readable_top_level_symbols(
    tmp_path: Path,
) -> None:
    source = _fake_source(tmp_path)
    cases = source / "src/webarchiver/symbol_cases.py"
    cases.write_text(
        "# ModuleScopeNeedle\n"
        "class Container:\n"
        "    def method(self):\n"
        "        return 'NestedNeedle'\n\n"
        "FIRST_ALIAS = SECOND_ALIAS = 'MultiBindingNeedle'\n\n"
        "def duplicate():\n"
        "    return 'first'\n\n"
        "def duplicate():\n"
        "    return 'AmbiguousNeedle'\n",
        encoding="utf-8",
    )
    broken = source / "src/webarchiver/broken_symbols.py"
    broken.write_text(
        "BROKEN = 'ParseFailureNeedle'\ndef invalid(:\n",
        encoding="utf-8",
    )
    docs = source / "docs/architecture.md"
    docs.write_text("NonPythonNeedle\n", encoding="utf-8")
    root = tmp_path / "symbol-snapshot"
    build_agent_reference_tree(source, root)

    nested = search_reference_files(root, query="NestedNeedle")
    assert nested["items"] == [
        {
            "path": "src/webarchiver/symbol_cases.py",
            "line": 4,
            "column": 17,
            "symbol": "Container",
        }
    ]
    projection = read_reference_file(
        root,
        path=str(nested["items"][0]["path"]),
        symbol=str(nested["items"][0]["symbol"]),
    )
    assert "NestedNeedle" in projection["text"]

    multi_binding = search_reference_files(root, query="MultiBindingNeedle")
    assert multi_binding["items"] == [
        {
            "path": "src/webarchiver/symbol_cases.py",
            "line": 6,
            "column": 31,
            "symbol": "FIRST_ALIAS",
        }
    ]
    multi_projection = read_reference_file(
        root,
        path=str(multi_binding["items"][0]["path"]),
        symbol=str(multi_binding["items"][0]["symbol"]),
    )
    assert multi_projection["text"] == (
        "FIRST_ALIAS = SECOND_ALIAS = 'MultiBindingNeedle'"
    )

    for query in (
        "ModuleScopeNeedle",
        "AmbiguousNeedle",
        "ParseFailureNeedle",
        "NonPythonNeedle",
    ):
        result = search_reference_files(root, query=query)
        assert len(result["items"]) == 1
        assert set(result["items"][0]) == {"path", "line", "column"}


@pytest.mark.parametrize("path", ("../secret.txt", "/tmp/secret.txt"))
def test_reference_apis_reject_escape_and_absolute_paths(
    tmp_path: Path,
    path: str,
) -> None:
    _source, root, _result = _build_fake_snapshot(tmp_path)

    with pytest.raises((ValueError, PathSafetyError)):
        read_reference_file(root, path=path)
    with pytest.raises((ValueError, PathSafetyError)):
        list_reference_files(root, prefix=path)
    with pytest.raises((ValueError, PathSafetyError)):
        search_reference_files(root, query="safe", prefix=path)


def test_reference_apis_fail_closed_after_symlink_tampering(tmp_path: Path) -> None:
    _source, root, _result = _build_fake_snapshot(tmp_path)
    target = root / "src/webarchiver/core.py"
    target.unlink()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    target.symlink_to(outside)

    with pytest.raises(PathSafetyError, match="symlink"):
        list_reference_files(root)
    with pytest.raises(PathSafetyError, match="symlink"):
        read_reference_file(root, path="src/webarchiver/core.py")
    with pytest.raises(PathSafetyError, match="symlink"):
        search_reference_files(root, query="secret")
