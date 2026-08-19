from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from aichiver.site_ai.authoring.generation import reference as agent_reference_module
from aichiver.site_ai.authoring.generation.reference import (
    REFERENCE_MANIFEST_FILE,
    REFERENCE_PROFILE,
    build_agent_reference_tree,
    list_reference_files,
    read_reference_file,
    search_reference_files,
    validate_agent_reference_tree,
)
from aichiver.site_ai.package.path_safety import PathSafetyError

_MODEL_HIDDEN_RUNTIME_FILES = (
    "src/aichiver/site_ai/authoring/generation/reference.py",
    "src/aichiver/site_ai/authoring/process/lock_guard.py",
    "src/aichiver/site_ai/authoring/agents/failures.py",
    "src/aichiver/site_ai/authoring/agents/session_driver.py",
    "src/aichiver/site_ai/authoring/generation/constraints.py",
    "src/aichiver/site_ai/authoring/generation/conversation.py",
    "src/aichiver/site_ai/authoring/generation/errors.py",
    "src/aichiver/site_ai/authoring/generation/metrics.py",
    "src/aichiver/site_ai/authoring/generation/prompt_routing.py",
    "src/aichiver/site_ai/authoring/generation/provider.py",
    "src/aichiver/site_ai/authoring/generation/target_catalog.py",
    "src/aichiver/site_ai/authoring/generation/target_selection.py",
    "src/aichiver/site_ai/authoring/generation/visibility_inputs.py",
    "src/aichiver/site_ai/authoring/generation/workflow_admission.py",
    "src/aichiver/site_ai/authoring/generation/workflow_conversation.py",
    "src/aichiver/site_ai/authoring/generation/workflow_inputs.py",
    "src/aichiver/site_ai/authoring/generation/workflow_invocation.py",
    "src/aichiver/site_ai/authoring/generation/workflow_policy.py",
    "src/aichiver/site_ai/authoring/agents/codex/turn.py",
    "src/aichiver/site_ai/authoring/agents/codex/stream_budget.py",
    "src/aichiver/site_ai/authoring/generation/flow.py",
    "src/aichiver/site_ai/authoring/generation/prompts.py",
    "src/aichiver/site_ai/authoring/agents/supervisor.py",
    "src/aichiver/site_ai/authoring/generation/workflow_adapter.py",
    "src/aichiver/site_ai/authoring/tools/broker/audit.py",
    "src/aichiver/site_ai/authoring/tools/broker/budget.py",
    "src/aichiver/site_ai/authoring/tools/broker/models.py",
    "src/aichiver/site_ai/authoring/tools/broker/lifetime.py",
    "src/aichiver/site_ai/authoring/tools/broker/stage_gate.py",
    "src/aichiver/site_ai/authoring/tools/broker/broker.py",
    "src/aichiver/site_ai/authoring/tools/broker/transport.py",
    "src/aichiver/site_ai/authoring/tools/contracts.py",
    "src/aichiver/site_ai/authoring/review/candidate_visibility.py",
    "src/aichiver/site_ai/authoring/generation/guide.py",
    "src/aichiver/site_ai/authoring/visibility/__init__.py",
    "src/aichiver/site_ai/authoring/visibility/aggregate.py",
    "src/aichiver/site_ai/authoring/visibility/codex_rollout.py",
    "src/aichiver/site_ai/authoring/visibility/credentials.py",
    "src/aichiver/site_ai/authoring/visibility/mcp.py",
    "src/aichiver/site_ai/authoring/visibility/models.py",
    "src/aichiver/site_ai/authoring/visibility/python_source.py",
    "src/aichiver/site_ai/authoring/visibility/scan.py",
    "src/aichiver/site_ai/authoring/preflight/codex.py",
    "src/aichiver/site_ai/authoring/preflight/database.py",
    "src/aichiver/site_ai/authoring/preflight/filesystem.py",
    "src/aichiver/site_ai/authoring/preflight/host.py",
    "src/aichiver/site_ai/authoring/preflight/mcp.py",
    "src/aichiver/site_ai/authoring/preflight/paths.py",
    "src/aichiver/site_ai/authoring/preflight/providers.py",
    "src/aichiver/site_ai/authoring/preflight/report.py",
    "src/aichiver/site_ai/authoring/tools/catalog.py",
)

_HOST_ONLY_ORACLE_FILES = (
    "src/aichiver/site_ai/authoring/audit.py",
    "src/aichiver/site_ai/authoring/review/knowledge.py",
)
_HOST_ONLY_ORACLE_SENTINEL = (
    "PIXIV マリア様がみてる 127.0.0.1:20171 "
    "QUALIFICATION_EXACT_THREE_URLS ACCEPTANCE_ORACLE_SENTINEL"
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _fake_source(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    files = {
        "README.md": "# Project\n",
        "Makefile": "test:\n\tpytest\n",
        "pyproject.toml": "[project]\nname='example'\n",
        "docs/architecture.md": "architecture\n",
        "docs/requirements-and-framework.md": "authoritative fresh requirements\n",
        "docs/script-authoring.md": "fresh package authoring\n",
        "docs/script-runtime.md": "fresh trusted package runtime\n",
        "docs/site-ai-package-sdk-design-and-execution-plan.md": (
            "fresh package design\n"
        ),
        "src/site_package_sdk/__init__.py": (
            "class ProcessUrlResult:\n    pass\n\n"
            "class CaptureRef:\n    pass\n\n"
            "class RenderResult:\n    pass\n"
        ),
        "src/aichiver_site_package_sdk/__init__.py": "PUBLIC_SDK = True\n",
        "src/aichiver/site_ai/authoring/generation/prompts.py": (
            "AUTONOMOUS_BUILD_PROMPT = 'fresh'\n\n"
            "def build_autonomous_prompt():\n"
            "    return AUTONOMOUS_BUILD_PROMPT\n"
        ),
        "src/aichiver/site_ai/authoring/generation/guide.py": (
            "GENERATION_GUIDE_VERSION = 'fresh-v1'\n\n"
            "def read_generation_guide():\n"
            "    return GENERATION_GUIDE_VERSION\n"
        ),
        "src/aichiver/site_ai/package/contract.py": (
            "ROUTER_PATH = 'router.py'\n"
            "LIFECYCLE_PATH = 'lifecycle.py'\n\n"
            "def parse_package_contract(tree):\n"
            "    return tree\n"
        ),
        "src/aichiver/site_ai/runtime/context/base.py": (
            "class DirectContextDependencies:\n    pass\n\n"
            "class DirectProcessUrlContext:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/context/factory.py": (
            "class DirectContextFactory:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/context/browser.py": (
            "class DirectBrowserClient:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/context/http.py": (
            "class DirectHttpClient:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/context/archive.py": (
            "class DirectArchive:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/context/controls.py": (
            "class DirectPeriodicControl:\n    pass\n\n"
            "class DirectFrontendRegistration:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/context/urls.py": (
            "class DirectUrls:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/dispatch.py": (
            "class OperationServices:\n    pass\n\n"
            "def dispatch_operation():\n    return None\n"
        ),
        "src/aichiver/site_ai/runtime/protocol/operations.py": (
            "class OperationEnvelope:\n    pass\n\n"
            "class ProcessUrlOperation:\n    pass\n\n"
            "class RenderOperation:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/package_registry.py": (
            "class PackageRegistry:\n    pass\n\n" "class PackageSnapshot:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/settlement/driver.py": (
            "class SettlementDriver:\n    pass\n"
        ),
        "src/aichiver/site_ai/runtime/worker.py": (
            "class TrustedPackageWorker:\n    pass\n"
        ),
        "src/aichiver/site_ai/authoring/tools/catalog.py": (
            "TOOL_MARKER = 'NeedleLiteral'\n"
            "def site_ai_tool_definitions():\n"
            "    return 'NeedleLiteral'\n"
        ),
        "src/aichiver_site_package_sdk/base.py": (
            "class DefaultSiteScript:\n    pass\n\n"
            "def default_url_admission():\n    return None\n"
        ),
        "src/aichiver_site_package_sdk/context_types.py": (
            "class RouteContext:\n    pass\n\n"
            "class PackageOperationContext:\n    pass\n\n"
            "class LifecyclePrepareContext:\n    pass\n\n"
            "class RenderContext:\n    pass\n"
        ),
        "src/aichiver_site_package_sdk/pipelines/process_url.py": (
            "def default_process_hooks():\n    return ()\n"
        ),
        "src/aichiver/core.py": (
            "FIRST = 'NeedleLiteral'\n" "SECOND = 'safe'\n" "THIRD = 'NeedleLiteral'\n"
        ),
        # This simulates an untracked working-tree source file. The snapshot
        # must use the physical tree rather than Git's index or HEAD.
        "src/aichiver/untracked_runtime.py": "UNTRACKED = True\n",
        "migrations/env.py": "def migrate():\n    return None\n",
        "migrations/script.py.mako": "revision = ${repr(up_revision)}\n",
        "frontend/src/app/App.tsx": "export const App = () => <main />\n",
        "frontend/package.json": '{"name":"frontend"}\n',
        "config/url-safety-policy.json": '{"version":"safe"}\n',
        "config/topic-learning-policy.json": '{"version":"learning"}\n',
    }
    for relative, content in files.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return source


def _excluded_residue(source: Path) -> None:
    files = {
        ".git/HEAD": "prior-commit",
        ".artifacts/site-ai-real-generation/prior.json": "prior-answer",
        ".env": "TOKEN=private",
        "AGENTS.md": "injected root instruction",
        "config/topic-profile.json": "target-topic-private",
        "docs/script-runtime-capabilities.md": "legacy capability contract",
        "scripts/dev_live_smoke.py": "private-site-answer",
        "scripts/site_packages/knowledge/index.md": "prior-global-note",
        "tests/unit/site_ai/authoring/test_private.py": "private-proxy-endpoint",
        "src/aichiver/AGENTS.override.md": "injected nested instruction",
        "src/aichiver/__pycache__/core.pyc": "runtime residue",
        "src/aichiver/g2_benchmarks/url_wpt.py": "private-proxy-endpoint",
        **{
            relative: f"HOST_CONTROL = 'hidden-host-control:{index}'\n"
            for index, relative in enumerate(_MODEL_HIDDEN_RUNTIME_FILES)
        },
        "src/aichiver/site_ai/authoring/audit.py": ("host-only authoring budget audit"),
        "src/aichiver/site_ai/authoring/review/knowledge.py": "knowledge promotion oracle",
        "src/aichiver/application/generated_benchmarks.py": "evaluation answer",
        "frontend/src/features/site_ai/test/api.test.ts": "evaluation answer",
        "frontend/src/app/test/App.test.tsx": "evaluation answer",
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
    assert REFERENCE_PROFILE == "aichiver-site-ai-production-source-snapshot-v66"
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
        "docs/script-runtime.md",
        "docs/site-ai-package-sdk-design-and-execution-plan.md",
        "frontend/src/app/App.tsx",
        "migrations/env.py",
        "migrations/script.py.mako",
        "src/aichiver/core.py",
        "src/aichiver/site_ai/authoring/generation/prompts.py",
        "src/site_package_sdk/__init__.py",
        "src/aichiver/site_ai/authoring/generation/guide.py",
        "src/aichiver/site_ai/package/contract.py",
        "src/aichiver/site_ai/runtime/context/archive.py",
        "src/aichiver/site_ai/runtime/context/base.py",
        "src/aichiver/site_ai/runtime/context/browser.py",
        "src/aichiver/site_ai/runtime/context/controls.py",
        "src/aichiver/site_ai/runtime/context/factory.py",
        "src/aichiver/site_ai/runtime/context/http.py",
        "src/aichiver/site_ai/runtime/context/urls.py",
        "src/aichiver/site_ai/runtime/dispatch.py",
        "src/aichiver/site_ai/runtime/protocol/operations.py",
        "src/aichiver/site_ai/runtime/package_registry.py",
        "src/aichiver/site_ai/runtime/settlement/driver.py",
        "src/aichiver/site_ai/runtime/worker.py",
        "src/aichiver/site_ai/authoring/tools/catalog.py",
        "src/aichiver/untracked_runtime.py",
        "src/aichiver_site_package_sdk/__init__.py",
        "src/aichiver_site_package_sdk/base.py",
        "src/aichiver_site_package_sdk/context_types.py",
        "src/aichiver_site_package_sdk/pipelines/process_url.py",
    } <= paths
    assert set(_MODEL_HIDDEN_RUNTIME_FILES) <= paths
    assert set(_HOST_ONLY_ORACLE_FILES).isdisjoint(paths)
    for forbidden in (
        ".git",
        ".artifacts",
        ".env",
        "AGENTS.md",
        "AGENTS.override.md",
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
        prefix="src/aichiver/site_ai",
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

    assert "src/aichiver/site_ai/authoring/agents/codex/permissions.py" in paths
    assert "src/aichiver/site_ai/authoring/tools/draft_files.py" in paths
    assert "src/aichiver/site_ai/authoring/generation/reference.py" in paths
    assert "src/site_package_sdk/__init__.py" in paths
    assert "src/aichiver/site_ai/package/contract.py" in paths
    assert "src/aichiver/site_ai/runtime/context/factory.py" in paths
    assert "src/aichiver/site_ai/runtime/dispatch.py" in paths
    assert "src/aichiver/site_ai/runtime/protocol/operations.py" in paths
    assert "src/aichiver/site_ai/runtime/package_registry.py" in paths
    assert "src/aichiver/site_ai/runtime/settlement/driver.py" in paths
    assert "src/aichiver/site_ai/runtime/worker.py" in paths
    assert "src/aichiver_site_package_sdk/__init__.py" in paths
    assert set(_MODEL_HIDDEN_RUNTIME_FILES) <= paths
    assert set(_HOST_ONLY_ORACLE_FILES).isdisjoint(paths)
    assert "src/aichiver/site_ai/authoring/review/assets.py" in paths
    assert "docs/requirements-and-framework.md" in paths
    assert "docs/script-runtime.md" in paths
    assert "docs/site-ai-package-sdk-design-and-execution-plan.md" in paths
    assert "scripts/dev_live_smoke.py" not in paths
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
            prefix="src/aichiver/site_ai",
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
        "aichiver-site-ai-candidate-visibility-attestation-v1",
        "aichiver-site-ai-refused-draft-read-v1",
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
    _HOST_ONLY_ORACLE_FILES,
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
            Path("src/aichiver/site_ai/authoring/review/assets.py")
        )
        is True
    )


@pytest.mark.parametrize("mutation", ("edit", "delete", "add", "manifest"))
def test_snapshot_validation_detects_every_tree_mutation(
    tmp_path: Path,
    mutation: str,
) -> None:
    _source, root, result = _build_fake_snapshot(tmp_path)
    core = root / "src/aichiver/core.py"
    if mutation == "edit":
        core.chmod(0o644)
        core.write_text("changed\n", encoding="utf-8")
    elif mutation == "delete":
        core.unlink()
    elif mutation == "add":
        (root / "src/aichiver/extra.py").write_text("extra\n", encoding="utf-8")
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
    (replacement_source / "src/aichiver/core.py").write_text(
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
            path="src/aichiver/core.py",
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
    (replacement_source / "src/aichiver/core.py").write_text(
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
            path="src/aichiver/core.py",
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
    (symlink_source / "src/aichiver/escape.py").symlink_to(outside)
    with pytest.raises(PathSafetyError, match="symlink"):
        build_agent_reference_tree(symlink_source, tmp_path / "symlink-reference")

    if hasattr(os, "mkfifo"):
        special_source = _fake_source(tmp_path / "special-case")
        os.mkfifo(special_source / "src/aichiver/runtime.pipe")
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
    (source / "src/aichiver/core.py").write_text(marker, encoding="utf-8")
    with pytest.raises(ValueError, match="forbidden literal") as caught:
        build_agent_reference_tree(
            source,
            tmp_path / "literal-reference",
            forbidden_literals=(marker,),
        )
    assert marker not in str(caught.value)

    credential_source = _fake_source(tmp_path / "credential-case")
    (credential_source / "src/aichiver/core.py").write_text(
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

    first = list_reference_files(root, prefix="src/aichiver", limit=2, offset=0)
    second = list_reference_files(
        root,
        prefix="src/aichiver",
        limit=2,
        offset=int(first["next_offset"]),
    )
    assert len(first["items"]) == 2
    assert all(str(item["path"]).startswith("src/aichiver/") for item in first["items"])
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
    assert (
        "docs/script-runtime.md is the concise current runtime contract"
        in workflow["instruction"]
    )
    assert "read only the returned top-level Python symbol" in workflow["instruction"]
    assert "router.py:route" in workflow["instruction"]
    assert "lifecycle.py:prepare/trial" in workflow["instruction"]
    entrypoint_paths = {str(item["path"]) for item in workflow["entrypoints"]}
    assert entrypoint_paths == {
        "docs/script-runtime.md",
        "src/site_package_sdk/__init__.py",
        "src/aichiver/site_ai/package/contract.py",
        "src/aichiver/site_ai/runtime/context/archive.py",
        "src/aichiver/site_ai/runtime/context/base.py",
        "src/aichiver/site_ai/runtime/context/controls.py",
        "src/aichiver/site_ai/runtime/context/factory.py",
        "src/aichiver/site_ai/runtime/context/urls.py",
        "src/aichiver/site_ai/runtime/dispatch.py",
        "src/aichiver/site_ai/runtime/protocol/operations.py",
        "src/aichiver/site_ai/runtime/package_registry.py",
        "src/aichiver/site_ai/runtime/worker.py",
        "src/aichiver_site_package_sdk/base.py",
        "src/aichiver_site_package_sdk/context_types.py",
        "src/aichiver_site_package_sdk/pipelines/process_url.py",
    }
    page = read_reference_file(
        root,
        path="src/aichiver/core.py",
        offset=8,
        max_chars=13,
    )
    assert page["path"] == "src/aichiver/core.py"
    assert page["text"] == "'NeedleLitera"
    assert str(root) not in json.dumps(page)

    assignment = read_reference_file(
        root,
        path="src/aichiver/site_ai/package/contract.py",
        symbol="ROUTER_PATH",
    )
    context_class = read_reference_file(
        root,
        path="src/aichiver/site_ai/runtime/context/factory.py",
        symbol="DirectContextFactory",
    )
    contract_function = read_reference_file(
        root,
        path="src/aichiver/site_ai/package/contract.py",
        symbol="parse_package_contract",
    )
    assert assignment["text"] == "ROUTER_PATH = 'router.py'"
    assert context_class["text"].startswith("class DirectContextFactory")
    assert contract_function["text"].startswith("def parse_package_contract")

    with pytest.raises(ValueError, match="ASCII Python identifier"):
        read_reference_file(
            root,
            path="src/aichiver/site_ai/package/contract.py",
            symbol="parse_package_contract()",
        )


def test_bounded_literal_search_returns_only_locations_and_paginates(
    tmp_path: Path,
) -> None:
    _source, root, _result = _build_fake_snapshot(tmp_path)

    first = search_reference_files(
        root,
        query="NeedleLiteral",
        prefix="src/aichiver",
        limit=2,
    )
    assert first["total"] == 2
    assert first["matched_file_count"] == 1
    assert first["items"] == [
        {
            "path": "src/aichiver/core.py",
            "line": 1,
            "column": 10,
            "symbol": "FIRST",
        },
        {
            "path": "src/aichiver/core.py",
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
    cases = source / "src/aichiver/symbol_cases.py"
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
    broken = source / "src/aichiver/broken_symbols.py"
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
            "path": "src/aichiver/symbol_cases.py",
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
            "path": "src/aichiver/symbol_cases.py",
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
    target = root / "src/aichiver/core.py"
    target.unlink()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    target.symlink_to(outside)

    with pytest.raises(PathSafetyError, match="symlink"):
        list_reference_files(root)
    with pytest.raises(PathSafetyError, match="symlink"):
        read_reference_file(root, path="src/aichiver/core.py")
    with pytest.raises(PathSafetyError, match="symlink"):
        search_reference_files(root, query="secret")
