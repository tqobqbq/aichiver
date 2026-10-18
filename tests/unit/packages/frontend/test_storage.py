from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.packages.frontend.materialize import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
)
from aichiver.packages.frontend.models import FrontendCurrentUnavailable
from aichiver.packages.frontend.storage import FrontendReleaseStorage

_REGISTRATION = FrontendRegistrationIdentity("console", "frontend/dist")


def _source(root: Path) -> Path:
    source = root / "source"
    static = source / "frontend" / "dist"
    static.mkdir(parents=True)
    (static / "index.html").write_text(
        f'<base href="{FRONTEND_BASE_PLACEHOLDER}">', encoding="utf-8"
    )
    (static / "app.js").write_text("console.log(1)", encoding="utf-8")
    return source


def _materialize(storage: FrontendReleaseStorage, source: Path, revision: str) -> Path:
    return storage.materialize(
        package_id=7, source_root=source, registration=_REGISTRATION, package_revision=revision
    )


def test_storage_reuses_revision_and_reads_assets_with_spa_fallback(tmp_path: Path) -> None:
    source = _source(tmp_path)
    storage = FrontendReleaseStorage(tmp_path / "browser")
    revision = "c" * 40

    root = _materialize(storage, source, revision)
    (source / "frontend" / "dist" / "app.js").write_text("changed", encoding="utf-8")

    assert _materialize(storage, source, revision) == root == storage.release_root(7, revision)
    asset = storage.resolve(7, revision, "app.js")
    assert (asset.path.read_bytes(), asset.media_type, asset.spa_fallback) == (
        b"console.log(1)", "text/javascript", False
    )
    fallback = storage.resolve(7, revision, "settings/profile")
    assert (fallback.relative_path, fallback.spa_fallback) == ("index.html", True)
    assert f"/frontend/console/_rev/{revision}/".encode() in fallback.path.read_bytes()
    assert [path.name for path in root.parent.iterdir()] == [revision]


def test_storage_read_requires_a_published_release(tmp_path: Path) -> None:
    source = _source(tmp_path)
    storage = FrontendReleaseStorage(tmp_path / "browser")
    with pytest.raises(FrontendCurrentUnavailable):
        storage.resolve(7, "a" * 40, "index.html")

    root = _materialize(storage, source, "a" * 40)
    (root / "index.html").unlink()
    with pytest.raises(FileNotFoundError):
        storage.resolve(7, "a" * 40, "missing")


def test_maintenance_lists_and_discards_revisions_and_packages(tmp_path: Path) -> None:
    source = _source(tmp_path)
    storage = FrontendReleaseStorage(tmp_path / "browser")
    assert (storage.package_ids(), storage.revisions(7)) == ([], [])
    kept, discarded = "a" * 40, "b" * 40
    for revision in (kept, discarded):
        _materialize(storage, source, revision)
    interrupted = storage.release_root(7, f".{kept}.{'0' * 32}")
    interrupted.mkdir()
    storage.materialize(
        package_id=8, source_root=source, registration=_REGISTRATION, package_revision=kept
    )

    assert storage.package_ids() == [7, 8]
    assert storage.revisions(7) == sorted((kept, discarded, interrupted.name))
    assert storage.discard(7, discarded) is True
    assert storage.discard(7, discarded) is False
    assert storage.discard(7, interrupted.name) is True
    assert storage.revisions(7) == [kept]
    assert storage.discard_package(7) is True
    assert storage.discard_package(7) is False
    assert storage.package_ids() == [8]
