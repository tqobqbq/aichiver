from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_repository_structure_doc_exists() -> None:
    assert (ROOT / "docs/repository-structure.md").exists()


def test_repository_structure_doc_marks_canonical_entrypoints_and_transition_debt() -> None:
    structure = _read("docs/repository-structure.md")

    assert not (ROOT / "src/webarchiver/api/routes_workspaces.py").exists()
    assert "文档层级" in structure
    assert "docs/current-state-and-architecture-debt.md" in structure
    assert "src/webarchiver/api/runtime.py" in structure
    assert "src/webarchiver/application/" in structure
    assert "src/webarchiver/application/storage_lifecycle.py" in structure
    assert "src/webarchiver/route_packages/" in structure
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
