from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.packages.layout import PackageLayout


def test_package_zero_is_read_live_until_first_publication(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("aichiver.packages.console.queries.require_package", lambda *args: SimpleNamespace(current_commit_oid=None))
    default = tmp_path / "default-package"
    default.mkdir()
    (default / "router.py").write_text("def select(url, function_name, kwargs):\n    return None\n")
    console = SiteAiConsoleService(
        layout=PackageLayout(tmp_path / "state", default), exports=None, workflow=None,  # type: ignore[arg-type]
    )

    page = console.package_file(None, package_id=0, relative_path="router.py", offset=0, limit=64)  # type: ignore[arg-type]
    listing = console.package_files(None, package_id=0, offset=0, limit=10)  # type: ignore[arg-type]

    assert page["current_commit_oid"] is None
    assert page["content"] == "def select(url, function_name, kwargs):\n    return None\n"
    assert listing["current_commit_oid"] is None
    assert [row["path"] for row in listing["items"]] == ["router.py"]  # type: ignore[union-attr]


def test_package_zero_reads_published_source_after_activation(tmp_path: Path, monkeypatch) -> None:
    default = tmp_path / "deployment"
    default.mkdir()
    default.joinpath("router.py").write_text("old deployment")
    published = tmp_path / "published"
    published.mkdir()
    published.joinpath("router.py").write_text("reviewed repair")
    commit = "a" * 40
    monkeypatch.setattr("aichiver.packages.console.queries.require_package",
                        lambda *args: SimpleNamespace(current_commit_oid=commit))
    calls = []
    def materialize(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(source=published)
    console = SiteAiConsoleService(layout=PackageLayout(tmp_path / "state", default),
                                   exports=SimpleNamespace(materialize=materialize), workflow=None)
    page = console.package_file(None, package_id=0, relative_path="router.py", offset=0, limit=64)
    assert page["content"] == "reviewed repair"
    assert page["current_commit_oid"] == commit
    assert calls == [{"package_id": 0, "commit_oid": commit}]
