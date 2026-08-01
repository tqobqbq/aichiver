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
SOURCE_PATH_RE = re.compile(r"src/webarchiver/[A-Za-z0-9_./-]+\.py")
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
        "src/webarchiver/api/app.py",
        "src/webarchiver/application/",
        "src/webarchiver/db/",
        "src/webarchiver/replay/",
        "src/webarchiver/route_packages/",
        "src/webarchiver/script_runtime/",
        "src/webarchiver/site_ai/",
        "src/webarchiver/worker/",
        "frontend/",
        "src/webarchiver/web/dist",
    ):
        assert path in structure

    for removed in (
        "src/webarchiver/auth",
        "src/webarchiver/graph",
        "src/webarchiver/ingest",
        "src/webarchiver/routes",
        "src/webarchiver/web/static",
        "src/webarchiver/web/templates",
    ):
        assert not (ROOT / removed).exists(), removed

    assert (ROOT / "frontend/package.json").is_file()
    assert (ROOT / "frontend/vite.config.ts").is_file()


def test_current_state_uses_the_dirty_tree_and_records_real_gaps() -> None:
    debt = _read("docs/current-state-and-architecture-debt.md")

    for fact in (
        "dirty working tree",
        "0106_unix_json_times",
        "SiteAiRecordView.record_json",
        "global_politeness.py",
        "trial URL 数量配额",
    ):
        assert fact in debt

    assert "当前已提交代码" not in debt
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
        "site_packages/",
        ".webarchiver-site-ai/runs",
        "manifest.json",
        "router.py",
        "0.py",
        "0.codec.html",
        "webarchiver script-doctor <path>",
    ):
        assert identifier in route_tree


def test_template_tree_codec_reference_documents_stable_contract_tokens() -> None:
    reference = _read("docs/template-tree-codec-contract-reference.md")

    for identifier in (
        "codec_version",
        "{{#each field}}",
        "data-wa--assert-depth",
        "prepare_codec_template()",
        "Unknown config keys",
    ):
        assert identifier in reference


def test_script_runtime_capabilities_reference_documents_current_policy() -> None:
    reference = _read("docs/script-runtime-capabilities.md")

    for identifier in (
        "2026-05-16.1",
        "2026-07-25.1",
        "`requests_fetch`",
        "`browser_click`",
        "`requests_only`",
        "`browser_first`",
    ):
        assert identifier in reference


def test_worker_isolation_matrix_documents_current_boundary() -> None:
    matrix = _read("docs/worker-isolation-matrix.md")

    for boundary in (
        "not an OS/container sandbox",
        "`WorkerExecutionService.execute_trial_capture()` runs in a subprocess",
        "Trial work can run inside isolated trial schemas",
        "There is no global outbound network sandbox",
        "`RLIMIT_AS`",
        "worker-preflight --check-db",
    ):
        assert boundary in matrix


def test_graph_boundary_matches_the_absent_graph_package() -> None:
    boundary = _read("docs/graph-boundary.md")

    assert not (ROOT / "src/webarchiver/graph").exists()
    for graph_type in ("Link graph", "Site structure graph", "Template graph"):
        assert graph_type in boundary
    assert "does not exist" in boundary
