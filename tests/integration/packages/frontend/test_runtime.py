from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from aichiver.db.models import SiteAiPackage
from tests.helpers.routing import writer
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
        id=7, current_commit_oid="c" * 40,
        frontend_registered_name="console",
    )
    db.add(package)
    db.flush()
    return package


def test_package_zero_is_materialized_again_at_every_start(db: Session, tmp_path: Path) -> None:
    db.add(SiteAiPackage(id=0))
    db.flush()
    snapshot = _deployment(tmp_path / "deployment")
    storage = FrontendReleaseStorage(tmp_path / "published")
    runtime = _runtime(snapshot, storage)

    release = runtime.resolve_static(db, "builtin", "deployment")
    assert release == runtime.resolve_current(db, "builtin") == FrontendRelease(0, "deployment")
    assert b"/frontend/builtin/_rev/deployment/" in runtime.resolve_asset(release, "").path.read_bytes()

    (snapshot.source / "browser" / "index.html").write_text("new deployment")
    assert b"new deployment" not in runtime.resolve_asset(release, "").path.read_bytes()
    assert _runtime(snapshot, storage).resolve_asset(release, "").path.read_bytes() == b"new deployment"
    for revision in ("a" * 40, "../escape", "DEPLOYMENT"):
        with pytest.raises(FrontendReleaseGone):
            runtime.resolve_static(db, "builtin", revision)
        with pytest.raises(FrontendRevisionChanged):
            runtime.resolve_action(db, "builtin", revision)


def test_package_zero_published_frontend_survives_restart_and_replaces_deployment(db: Session, tmp_path: Path) -> None:
    package = SiteAiPackage(id=0)
    db.add(package)
    db.flush()
    snapshot = _deployment(tmp_path / "deployment")
    storage = FrontendReleaseStorage(tmp_path / "published")
    runtime = _runtime(snapshot, storage)
    job = writer(db, package.id)
    db.flush()
    with pytest.raises(FrontendCurrentUnavailable):
        runtime.resolve_current(db, "builtin")

    from aichiver.packages.contract import read_frontend_registration
    published = _deployment(tmp_path / "candidate", "repaired")
    registration = read_frontend_registration(published.source)
    storage.materialize(package_id=0, source_root=published.source,
                        registration=registration, package_revision="c" * 40)
    package.current_commit_oid = "c" * 40
    package.frontend_registered_name = "repaired"
    job.state = "succeeded"
    db.flush()
    runtime = _runtime(snapshot, storage)
    release = runtime.resolve_current(db, "repaired")
    assert release == FrontendRelease(0, "c" * 40)
    assert runtime.resolve_asset(release, "").path.is_file()
    with pytest.raises(FrontendNotFound):
        runtime.resolve_current(db, "builtin")
    with pytest.raises(FrontendReleaseGone):
        runtime.resolve_static(db, "builtin", "deployment")
    package.frontend_registered_name = None
    db.flush()
    with pytest.raises(FrontendNotFound):
        runtime.resolve_current(db, "builtin")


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

    job = writer(db, package.id)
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
    db.flush()
    with pytest.raises(FrontendNotFound):
        runtime.resolve_current(db, "console")
    with pytest.raises(FrontendRevisionChanged):
        runtime.resolve_action(db, "console", "d" * 40)
