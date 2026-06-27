import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CURRENT_ENTRYPOINT_DOCS = [
    "README.md",
    "docs/architecture.md",
    "docs/requirements-and-framework.md",
    "docs/repository-structure.md",
    "docs/implementation-plan.md",
    "docs/script-authoring.md",
    "docs/code-structure-completion-review.md",
]
SOURCE_PATH_RE = re.compile(r"src/webarchiver/[A-Za-z0-9_./-]+\.py")


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_repository_structure_doc_exists() -> None:
    assert (ROOT / "docs/repository-structure.md").exists()


def test_current_entrypoint_docs_reference_existing_source_files() -> None:
    missing: list[str] = []
    for doc in CURRENT_ENTRYPOINT_DOCS:
        text = _read(doc)
        for match in SOURCE_PATH_RE.finditer(text):
            source_path = match.group(0)
            if "..." in source_path:
                continue
            if not (ROOT / source_path).exists():
                missing.append(f"{doc}: {source_path}")

    assert missing == []


def test_repository_structure_doc_marks_canonical_entrypoints_and_transition_debt() -> None:
    structure = _read("docs/repository-structure.md")

    assert not (ROOT / "src/webarchiver/api/routes_workspaces.py").exists()
    assert not (ROOT / "src/webarchiver/auth/__init__.py").exists()
    assert not (ROOT / "src/webarchiver/ingest/__init__.py").exists()
    assert not (ROOT / "src/webarchiver/routes/__init__.py").exists()
    assert not (ROOT / "src/webarchiver/graph/__init__.py").exists()
    assert "文档层级" in structure
    assert "docs/current-state-and-architecture-debt.md" in structure
    assert "docs/graph-boundary.md" in structure
    assert "docs/script-runtime-capabilities.md" in structure
    assert "docs/template-tree-codec-contract-reference.md" in structure
    assert "docs/worker-isolation-matrix.md" in structure
    assert "src/webarchiver/api/runtime.py" in structure
    assert "runtime_search.py" in structure
    assert "runtime_scripts.py" in structure
    assert "runtime_review.py" in structure
    assert "runtime_site_ai.py" in structure
    assert "review_dossier.py" in structure
    assert "model_base.py" in structure
    assert "model_codes.py" in structure
    assert "model_captures.py" in structure
    assert "model_frontier.py" in structure
    assert "model_site_ai.py" in structure
    assert "src/webarchiver/replay/" in structure
    assert "capture_lookup.py" in structure
    assert "dependency_index.py" in structure
    assert "memento_formats.py" in structure
    assert "memento_http.py" in structure
    assert "memento_profiles.py" in structure
    assert "memento_service.py" in structure
    assert "readiness_profiles.py" in structure
    assert "urlkey_index.py" in structure
    assert "src/webarchiver/application/" in structure
    assert "src/webarchiver/application/storage_lifecycle.py" in structure
    assert "capture_manifest.py" in structure
    assert "capture_replay_interpretation.py" in structure
    assert "capture_revisit_profile.py" in structure
    assert "script_execution_types.py" in structure
    assert "frontier_projection_builder.py" in structure
    assert "frontier_projection_service.py" in structure
    assert "frontier_repository.py" in structure
    assert "frontier_runtime_queue.py" in structure
    assert "frontier_run_payloads.py" in structure
    assert "frontier_run_state.py" in structure
    assert "frontier_attempt_audit.py" in structure
    assert "frontier_feedback.py" in structure
    assert "artifact_storage_inventory.py" in structure
    assert "artifact_storage_health.py" in structure
    assert "artifact_storage_cleanup.py" in structure
    assert "artifact_storage_repair.py" in structure
    assert "topic_active_learning.py" in structure
    assert "topic_frontier_learning.py" in structure
    assert "topic_frontier_learning_payloads.py" in structure
    assert "generated_benchmark_payloads.py" in structure
    assert "generated_benchmark_examples.py" in structure
    assert "generated_benchmark_quality.py" in structure
    assert "generated_benchmarks.py" in structure
    assert "topic_review_payloads.py" in structure
    assert "topic_scorer_training.py" in structure
    assert "src/webarchiver/route_packages/" in structure
    assert "lifecycle.py" in structure
    assert "generation_inputs.py" in structure
    assert "generation_payloads.py" in structure
    assert "generation_workflow.py" in structure
    assert "package_paths.py" in structure
    assert "package_lineage.py" in structure
    assert "package_io.py" in structure
    assert "package_materialization.py" in structure
    assert "round_trip_samples.py" in structure
    assert "agent_run_config.py" in structure
    assert "package_promotion.py" in structure
    assert "package_crawlers.py" in structure
    assert "package_migration.py" in structure
    assert "trial_governance.py" in structure
    assert "package_governance.py" in structure
    assert "review_governance.py" in structure
    assert "autonomy.py" in structure
    assert "codec_governance.py" in structure
    assert "codec_governance_meta.py" in structure
    assert "codec_governance_validation.py" in structure
    assert "codec_loader.py" in structure
    assert "historical_acceptance.py" in structure
    assert "execution.py" in structure
    assert "execution_assertions.py" in structure
    assert "tool_queries_support.py" in structure
    assert "tool_queries_apex.py" in structure
    assert "tool_queries_sql.py" in structure
    assert "tool_catalog.py" in structure
    assert "tool_queries.py" in structure
    assert "tool_codec.py" in structure
    assert "tools.py" in structure
    assert "src/webarchiver/worker/" in structure
    assert "metadata-only" in structure
    assert "不维护内容正文索引表" in structure
    assert "routes_workspaces.py` 已删除" in structure
    assert "routes_extractors.py` stub 已删除" in structure
    assert "历史认证辅助模块已经删除" in structure
    assert "script_persistence.py`（历史持久化入口，仍在当前已提交树中）" not in structure
    assert "routes_extractors.py` 仍存在并已挂载" not in structure
    assert "认证包当前仍包含历史认证辅助模块" not in structure
    assert "兼容" in structure


def test_current_state_doc_exists_and_lists_key_gaps() -> None:
    debt = _read("docs/current-state-and-architecture-debt.md")

    assert "script_routes" in debt
    assert "api/app.py" in debt
    assert "routes_extractors.py` 已删除" in debt
    assert "src/webarchiver/auth/password_auth.py" in debt
    assert "routes_extractors.py` 仍存在" not in debt
    assert "认证辅助模块已经删除" not in debt
    assert "application/" in debt


def test_status_summaries_reflect_landed_smoke_and_dashboard_surfaces() -> None:
    docs = {
        "docs/architecture.md": ["capture/replay/search", "run-topic", "site-ai dry-run"],
        "docs/g1-single-url-archive.md": ["test_capture_replay_search_smoke.py"],
        "docs/g2-topic-frontier-loop.md": ["test_frontier_local_crawl_smoke.py", "discovery diagnostics"],
        "docs/g3-ai-extractor-generation.md": ["test_site_ai_dry_run_smoke.py", "Operator Dashboard"],
        "docs/g4-integrated-run-topic.md": ["test_run_topic_local_smoke_runs_seed_and_frontier_loop"],
        "docs/setup-local.md": ["WEBARCHIVER_LIVE_SMOKE=1", "Operator Dashboard"],
        "docs/requirements-and-framework.md": ["site-ai dry-run smoke", "Operator Dashboard"],
        "docs/implementation-plan.md": ["integration smoke", "低基数错误输出已落地"],
        "docs/rollout.md": ["Operator Dashboard 已集中展示"],
        "docs/security.md": ["extension JS smoke 已落地"],
    }
    stale_phrases = [
        "capture → storage → replay → search 还缺本机端到端 smoke",
        "small local crawl fixture 仍未补齐",
        "discovery pipeline 每一步输出仍需诊断化",
        "live smoke 与默认单元测试仍需明确分离",
        "agent dry-run fixture 仍需覆盖",
        "本机 E2E smoke 仍未覆盖完整链路",
        "live-network smokes 仍需独立 opt-in suite",
        "dashboard 还未把 schema、frontier、site-ai、handoff 状态集中显示",
        "integration smoke、extension smoke、dashboard、低基数错误输出仍未完成",
        "operator dashboard 还未集中展示 package review 和 pending handoff",
        "extension 端还缺 JS/browser smoke",
    ]

    for path, required_phrases in docs.items():
        text = _read(path)
        for phrase in required_phrases:
            assert phrase in text, path
        for phrase in stale_phrases:
            assert phrase not in text, f"{path}: stale phrase {phrase!r}"


def test_route_package_runtime_tree_example_documents_non_committed_shape() -> None:
    route_tree = _read("docs/examples/route-package-tree.md")

    assert "site_packages/" in route_tree
    assert ".site_ai_staging/" in route_tree
    assert "manifest.json" in route_tree
    assert "router.py" in route_tree
    assert "0.py" in route_tree
    assert "0.codec.html" in route_tree
    assert "webarchiver script-doctor <path>" in route_tree


def test_template_tree_codec_contract_reference_documents_current_contract() -> None:
    reference = _read("docs/template-tree-codec-contract-reference.md")

    assert "codec_version" in reference
    assert "{{#each field}}" in reference
    assert "data-wa--assert-depth" in reference
    assert "prepare_codec_template()" in reference
    assert "Unknown config keys and unknown hole metadata keys are rejected" in reference


def test_script_runtime_capabilities_reference_documents_current_policy() -> None:
    reference = _read("docs/script-runtime-capabilities.md")

    assert "2026-05-16.1" in reference
    assert "`requests_fetch`" in reference
    assert "`browser_click`" in reference
    assert "`requests_only`" in reference
    assert "`browser_first` remains blocked until the script has an explicit reviewed grant" in reference


def test_worker_isolation_matrix_documents_current_boundary() -> None:
    matrix = _read("docs/worker-isolation-matrix.md")

    assert "not an OS/container sandbox" in matrix
    assert "Trial execution can run in a subprocess" in matrix
    assert "Trial work can run inside isolated trial schemas" in matrix
    assert "There is no global outbound network sandbox" in matrix
    assert "worker-preflight --check-db" in matrix


def test_graph_boundary_documents_empty_graph_directory() -> None:
    boundary = _read("docs/graph-boundary.md")

    assert "intentionally empty today" in boundary
    assert "Link graph" in boundary
    assert "Site structure graph" in boundary
    assert "Template graph" in boundary
    assert "Only create code under `src/webarchiver/graph/`" in boundary
