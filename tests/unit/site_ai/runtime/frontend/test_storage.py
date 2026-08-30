from __future__ import annotations

from pathlib import Path

import pytest

import aichiver.site_ai.runtime.frontend.storage as storage_module
from aichiver.site_ai.extensions.frontend import (
    FRONTEND_BASE_PLACEHOLDER,
    FRONTEND_RELEASE_READY_MARKER,
    FrontendRegistrationIdentity,
    frontend_revision_token,
)
from aichiver.site_ai.package.errors import SitePackageError
from aichiver.site_ai.runtime.frontend import (
    FrontendManifest,
    FrontendReleaseStorage,
    FrontendStorageError,
)


def _manifest(
    *,
    package_id: int = 7,
    source_revision: str = "c" * 40,
    name: str | None = "console",
) -> FrontendManifest:
    registration = (
        None if name is None else FrontendRegistrationIdentity(name, "frontend/dist")
    )
    revision = frontend_revision_token(
        package_id=package_id,
        source_revision=source_revision,
        registration=registration,
    )
    return FrontendManifest(
        package_id=package_id,
        package_revision=revision,
        source_revision=source_revision,
        registered_name=None if registration is None else registration.name,
        static_root=None if registration is None else registration.static_root,
    )


def _source(root: Path) -> Path:
    source = root / "source"
    static = source / "frontend" / "dist"
    static.mkdir(parents=True)
    (static / "index.html").write_text(
        f'<base href="{FRONTEND_BASE_PLACEHOLDER}">',
        encoding="utf-8",
    )
    return source


def test_storage_reuses_revision_and_reads_only_the_requested_asset(tmp_path: Path) -> None:
    source = _source(tmp_path)
    manifest = _manifest()
    storage = FrontendReleaseStorage(tmp_path / "browser")
    materialized = storage.materialize(
        package_id=manifest.package_id,
        source_root=source,
        registration=manifest.registration,
        package_revision=manifest.package_revision,
    )
    repeated = storage.materialize(
        package_id=manifest.package_id,
        source_root=source,
        registration=manifest.registration,
        package_revision=manifest.package_revision,
    )
    assert repeated.root == materialized.root

    asset = storage.read(manifest, "settings/profile")

    assert asset.relative_path == "index.html"
    assert asset.spa_fallback is True
    assert f"/_rev/{manifest.package_revision}/".encode() in asset.content


def test_storage_rejects_an_existing_revision_without_publication_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    manifest = _manifest()
    storage = FrontendReleaseStorage(tmp_path / "browser")
    target = storage.release_root(
        manifest.package_id,
        manifest.package_revision,
    )
    target.mkdir(parents=True)
    (target / "index.html").write_text("partial", encoding="utf-8")
    materialize_calls = 0

    def unexpected_materialize(**_kwargs: object) -> None:
        nonlocal materialize_calls
        materialize_calls += 1

    monkeypatch.setattr(storage_module, "materialize_frontend", unexpected_materialize)

    with pytest.raises(FrontendStorageError, match="readiness marker"):
        storage.materialize(
            package_id=manifest.package_id,
            source_root=source,
            registration=manifest.registration,
            package_revision=manifest.package_revision,
        )
    assert materialize_calls == 0


def test_storage_locate_requires_the_same_publication_proof_as_reads(
    tmp_path: Path,
) -> None:
    source = _source(tmp_path)
    manifest = _manifest()
    storage = FrontendReleaseStorage(tmp_path / "browser")

    materialized = storage.materialize(
        package_id=manifest.package_id,
        source_root=source,
        registration=manifest.registration,
        package_revision=manifest.package_revision,
    )

    assert storage.locate(
        manifest.package_id,
        manifest.package_revision,
    ) == materialized


def test_storage_recovers_only_its_own_rename_after_lost_ack(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    manifest = _manifest()
    storage = FrontendReleaseStorage(tmp_path / "browser")

    def rename_then_fail(staging: Path, target: Path) -> None:
        staging.rename(target)
        raise SitePackageError("publication acknowledgement was lost")

    monkeypatch.setattr(
        storage_module,
        "publish_directory_durably",
        rename_then_fail,
    )

    materialized = storage.materialize(
        package_id=manifest.package_id,
        source_root=source,
        registration=manifest.registration,
        package_revision=manifest.package_revision,
    )

    assert materialized.root == storage.release_root(
        manifest.package_id,
        manifest.package_revision,
    )
    assert (
        materialized.root / FRONTEND_RELEASE_READY_MARKER
    ).read_text() == manifest.package_revision


def test_storage_fails_closed_when_lost_ack_target_has_been_replaced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    manifest = _manifest()
    storage = FrontendReleaseStorage(tmp_path / "browser")

    def replace_after_rename(staging: Path, target: Path) -> None:
        staging.rename(target)
        target.rename(target.with_name(f"{target.name}.displaced"))
        target.mkdir()
        (target / FRONTEND_RELEASE_READY_MARKER).write_text(
            target.name,
            encoding="ascii",
        )
        raise SitePackageError("publication acknowledgement was lost")

    monkeypatch.setattr(
        storage_module,
        "publish_directory_durably",
        replace_after_rename,
    )

    with pytest.raises(FrontendStorageError, match="outcome is unknown"):
        storage.materialize(
            package_id=manifest.package_id,
            source_root=source,
            registration=manifest.registration,
            package_revision=manifest.package_revision,
        )


def test_discard_package_removes_only_the_exact_package_cache(
    tmp_path: Path,
) -> None:
    source = _source(tmp_path)
    first = _manifest(package_id=7, name="first")
    second = _manifest(package_id=8, name="second")
    storage = FrontendReleaseStorage(tmp_path / "browser")
    for manifest in (first, second):
        storage.materialize(
            package_id=manifest.package_id,
            source_root=source,
            registration=manifest.registration,
            package_revision=manifest.package_revision,
        )

    assert storage.discard_package(first.package_id) is True
    assert storage.discard_package(first.package_id) is False
    assert not storage.package_root(first.package_id).exists()
    assert storage.locate(
        second.package_id,
        second.package_revision,
    ).root.is_dir()


def test_discard_package_retries_a_detached_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _source(tmp_path)
    manifest = _manifest()
    storage = FrontendReleaseStorage(tmp_path / "browser")
    storage.materialize(
        package_id=manifest.package_id,
        source_root=source,
        registration=manifest.registration,
        package_revision=manifest.package_revision,
    )
    remove = storage_module._remove_private_staging
    failed = False

    def fail_once(path: Path, staging_root: Path) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise FrontendStorageError("injected cleanup failure")
        remove(path, staging_root)

    monkeypatch.setattr(storage_module, "_remove_private_staging", fail_once)

    with pytest.raises(FrontendStorageError, match="injected cleanup failure"):
        storage.discard_package(manifest.package_id)
    assert not storage.package_root(manifest.package_id).exists()
    assert storage.discard_package(manifest.package_id) is True
