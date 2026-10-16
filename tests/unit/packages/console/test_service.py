from __future__ import annotations

from pathlib import Path

from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.packages.layout import PackageLayout


def test_package_zero_is_read_live_from_the_deployment(tmp_path: Path) -> None:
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
