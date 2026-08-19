import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CORE_DOCS = (
    "README.md",
    "docs/requirements-and-framework.md",
    "docs/architecture.md",
    "docs/persistence-principles.md",
    "docs/repository-structure.md",
    "docs/current-state-and-architecture-debt.md",
)
SOURCE_PATH_RE = re.compile(r"src/aichiver/[A-Za-z0-9_./-]+\.py")
DOC_PATH_RE = re.compile(r"docs/[A-Za-z0-9_./-]+\.(?:md|txt)")
TEST_FILE_RE = re.compile(r"test_[A-Za-z0-9_]+\.py")


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_core_documentation_entrypoints_exist() -> None:
    assert [path for path in CORE_DOCS if not (ROOT / path).is_file()] == []


def test_core_docs_reference_existing_source_and_document_paths() -> None:
    missing: list[str] = []
    for doc in CORE_DOCS:
        text = _read(doc)
        references = set(SOURCE_PATH_RE.findall(text)) | set(DOC_PATH_RE.findall(text))
        for reference in sorted(references):
            if not (ROOT / reference).exists():
                missing.append(f"{doc}: {reference}")

    assert missing == []


def test_readme_declares_the_document_authority_order() -> None:
    readme = _read("README.md")
    authority = [
        "docs/requirements-and-framework.md",
        "docs/architecture.md",
        "docs/persistence-principles.md",
        "docs/repository-structure.md",
    ]

    assert "README 只提供入口" in readme
    assert [readme.index(path) for path in authority] == sorted(
        readme.index(path) for path in authority
    )


def test_repository_structure_matches_current_top_level_ownership() -> None:
    structure = _read("docs/repository-structure.md")

    for path in (
        "src/aichiver/api/app.py",
        "src/aichiver/application/",
        "src/aichiver/db/",
        "src/aichiver/site_ai/",
        "src/aichiver_site_package_sdk/",
        "src/site_package_sdk/",
        "scripts/site_packages/0/",
        "scripts/site_packages/_templates/",
        "migrations/",
        "frontend/",
        "src/aichiver/web/dist",
    ):
        assert path in structure

    for removed in (
        "src/aichiver/auth",
        "src/aichiver/graph",
        "src/aichiver/ingest",
        "src/aichiver/routes",
        "src/aichiver/web/static",
        "src/aichiver/web/templates",
    ):
        assert not (ROOT / removed).exists(), removed

    assert (ROOT / "frontend/package.json").is_file()
    assert (ROOT / "frontend/vite.config.ts").is_file()


def test_current_state_uses_the_dirty_tree_and_records_real_gaps() -> None:
    debt = _read("docs/current-state-and-architecture-debt.md")

    for fact in (
        "dirty working tree",
        "0001_fresh_schema",
        "router.route(ctx, url) -> handler",
        "src/aichiver/site_ai/runtime/",
        "package-owned `crawl_plans`",
        "PostgreSQL integration test",
    ):
        assert fact in debt

    assert "当前已提交代码" not in debt
    assert "0106_unix_json_times" not in debt
    assert "SiteAiRecordView.record_json" not in debt
    assert "content signature" not in debt.lower()


def test_operational_docs_only_name_existing_test_files() -> None:
    docs = (
        "docs/architecture.md",
        "docs/g1-single-url-archive.md",
        "docs/g2-topic-frontier-loop.md",
        "docs/g4-integrated-run-topic.md",
        "docs/setup-local.md",
        "docs/rollout.md",
    )
    test_names = {path.name for path in (ROOT / "tests").rglob("test_*.py")}
    missing: list[str] = []
    for doc in docs:
        for name in TEST_FILE_RE.findall(_read(doc)):
            if name not in test_names:
                missing.append(f"{doc}: {name}")

    assert missing == []


def test_route_package_runtime_tree_example_documents_runtime_and_review_shapes() -> None:
    route_tree = _read("docs/examples/route-package-tree.md")

    for identifier in (
        "router.py",
        "lifecycle.py",
        "route(ctx, url)",
        "can_admit_url/process_url/render",
        "periodic.py:TASKS",
        "frontend.py:handle",
        "refs/packages/42/accepted",
        "candidate root",
        "runtime releases",
        "browser releases",
    ):
        assert identifier in route_tree

    assert "不存在 `manifest.json`" in route_tree


def test_template_tree_codec_reference_documents_stable_format_tokens() -> None:
    reference = _read("docs/template-tree-codec-contract-reference.md")

    for identifier in (
        "codec_version",
        "{{#each field}}",
        "data-wa--assert-depth",
        "compile_codec_html()",
        "Unknown top-level config keys",
    ):
        assert identifier in reference


def test_script_runtime_capabilities_reference_documents_current_policy() -> None:
    reference = _read("docs/script-runtime-capabilities.md")

    for identifier in (
        "`router.route`",
        "`lifecycle.prepare/trial`",
        "`periodic.py:TASKS`",
        "`frontend.py:handle`",
        "`ctx.db`",
        "应用 DSN",
        "fully trusted",
        "不是安全验证",
    ):
        assert identifier in reference


def test_worker_isolation_matrix_documents_current_boundary() -> None:
    matrix = _read("docs/worker-isolation-matrix.md")

    for boundary in (
        "fully trusted disposable process",
        "`OperationEnvelope`",
        "direct root transaction",
        "route → handler → typed result",
        "schedule version/token",
        "stale 409",
        "`CaptureRef`",
        "不是权限边界",
    ):
        assert boundary in matrix


def test_graph_boundary_matches_the_absent_graph_package() -> None:
    boundary = _read("docs/graph-boundary.md")

    assert not (ROOT / "src/aichiver/graph").exists()
    for graph_type in ("Link graph", "Site structure graph", "Template graph"):
        assert graph_type in boundary
    assert "does not exist" in boundary


def test_active_site_ai_docs_only_describe_the_fresh_package_contract() -> None:
    active_docs = (
        "README.md",
        "docs/requirements-and-framework.md",
        "docs/architecture.md",
        "docs/script-runtime.md",
        "docs/script-runtime-capabilities.md",
        "docs/script-authoring.md",
        "docs/security.md",
        "docs/repository-structure.md",
        "docs/worker-isolation-matrix.md",
        "docs/graph-boundary.md",
        "docs/setup-local.md",
        "docs/current-state-and-architecture-debt.md",
        "docs/examples/route-package-tree.md",
        "docs/g1-single-url-archive.md",
        "docs/g2-topic-frontier-loop.md",
        "docs/g4-integrated-run-topic.md",
        "docs/persistence-principles.md",
        "docs/review-decisions.md",
        "docs/open-questions.md",
        "docs/template-tree-codec-contract-reference.md",
        "docs/site-ai-package-storage-simplification-plan.md",
        "docs/productization-readiness.md",
        "docs/operator-console.md",
        "docs/api-route-inventory.md",
        "docs/research-index.md",
    )
    forbidden = (
        "router.run",
        "router.py:run",
        "lifecycle.py:LIMITS",
        "ctx.submit_url",
        "ensure_crawl_plan",
        "crawl_plans.entrypoint",
        "apex-owned",
        "invocation_supervisor.py",
        "db_broker.py",
        "network namespace",
        "raw socket",
    )

    violations = [
        f"{path}: {term}"
        for path in active_docs
        for term in forbidden
        if term.casefold() in _read(path).casefold()
    ]
    assert violations == []
