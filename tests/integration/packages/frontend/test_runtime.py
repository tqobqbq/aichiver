from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiPackage
from aichiver.packages.frontend.materialize import FRONTEND_BASE_PLACEHOLDER
from aichiver.packages.frontend.models import (
    FrontendCurrentUnavailable,
    FrontendNotFound,
    FrontendRelease,
    FrontendReleaseGone,
    FrontendRevisionChanged,
)
from aichiver.packages.frontend.service import FrontendRuntime
from aichiver.packages.frontend.storage import FrontendReleaseStorage
from aichiver.packages.source.contracts import RuntimeSnapshot

pytestmark = pytest.mark.integration


def _deployment(root: Path, name: str = "builtin") -> RuntimeSnapshot:
    browser = root / "browser"
    browser.mkdir(parents=True)
    (root / "frontend.json").write_text(f'{{"name":"{name}","static_root":"browser"}}\n')
    (browser / "index.html").write_text(f'<base href="{FRONTEND_BASE_PLACEHOLDER}">')
    return RuntimeSnapshot(0, root, "deployment")


def _runtime(snapshot: RuntimeSnapshot, storage: FrontendReleaseStorage) -> FrontendRuntime:
    return FrontendRuntime(package_runtime=None, package_zero=snapshot, storage=storage)  # type: ignore[arg-type]


def _package(db: Session) -> SiteAiPackage:
    package = SiteAiPackage(
        id=7, is_active=True, current_commit_oid="c" * 40,
        frontend_registered_name="console", frontend_static_root="browser",
    )
    db.add(package)
    db.flush()
    return package


def test_package_zero_is_materialized_again_at_every_start(db: Session, tmp_path: Path) -> None:
    snapshot = _deployment(tmp_path / "deployment")
    storage = FrontendReleaseStorage(tmp_path / "published")
    runtime = _runtime(snapshot, storage)

    release = runtime.resolve_static(db, "builtin", "deployment")
    assert release == runtime.resolve_current(db, "builtin") == FrontendRelease(0, "deployment")
    assert b"/frontend/builtin/_rev/deployment/" in runtime.read_asset(release, "").content

    (snapshot.source / "browser" / "index.html").write_text("new deployment")
    assert b"new deployment" not in runtime.read_asset(release, "").content
    assert _runtime(snapshot, storage).read_asset(release, "").content == b"new deployment"
    for revision in ("a" * 40, "../escape", "DEPLOYMENT"):
        with pytest.raises(FrontendReleaseGone):
            runtime.resolve_static(db, "builtin", revision)
        with pytest.raises(FrontendRevisionChanged):
            runtime.resolve_action(db, "builtin", revision)


def test_currentness_tracks_activation_drain_and_registration_removal(db: Session, tmp_path: Path) -> None:
    package = _package(db)
    runtime = _runtime(RuntimeSnapshot(0, tmp_path, "deployment"), FrontendReleaseStorage(tmp_path / "published"))

    before = runtime.resolve_current(db, "console")
    assert before == FrontendRelease(7, "c" * 40)
    package.current_commit_oid = "d" * 40
    db.flush()
    with pytest.raises(FrontendReleaseGone):
        runtime.resolve_static(db, "console", before.revision)
    with pytest.raises(FrontendRevisionChanged):
        runtime.resolve_action(db, "console", before.revision)
    assert runtime.resolve_action(db, "console", "d" * 40).revision == "d" * 40

    package.is_active = False
    db.flush()
    for resolve in (
        lambda: runtime.resolve_current(db, "console"),
        lambda: runtime.resolve_action(db, "console", "d" * 40),
    ):
        with pytest.raises(FrontendCurrentUnavailable, match="updating"):
            resolve()
    with pytest.raises(FrontendReleaseGone):
        runtime.resolve_static(db, "console", before.revision)

    package.frontend_registered_name = None
    package.frontend_static_root = None
    db.flush()
    with pytest.raises(FrontendNotFound):
        runtime.resolve_current(db, "console")
    with pytest.raises(FrontendRevisionChanged):
        runtime.resolve_action(db, "console", "d" * 40)
