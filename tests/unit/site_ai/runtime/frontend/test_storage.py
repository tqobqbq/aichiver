from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.extensions.frontend import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
    frontend_revision_token,
)

from aichiver.site_ai.runtime.frontend import (
    FrontendCurrentUnavailable,
    FrontendIntegrityError,
    FrontendManifest,
    FrontendReleaseStorage,
)


def _manifest(
    *,
    package_id: int = 7,
    source_digest: str = "a" * 64,
    materialized_digest: str = "b" * 64,
    name: str | None = "console",
) -> FrontendManifest:
    registration = (
        None if name is None else FrontendRegistrationIdentity(name, "frontend/dist")
    )
    revision = frontend_revision_token(
        package_id=package_id,
        source_commit_oid="c" * 40,
        source_digest=source_digest,
        registration=registration,
    )
    return FrontendManifest(
        package_id=package_id,
        package_revision=revision,
        source_commit_oid="c" * 40,
        source_digest=source_digest,
        registered_name=None if registration is None else registration.name,
        static_root=None if registration is None else registration.static_root,
        materialized_digest=None if registration is None else materialized_digest,
    )


def test_storage_verifies_materialized_digest_and_spa_fallback(tmp_path: Path) -> None:
    source = tmp_path / "source"
    static = source / "frontend" / "dist"
    static.mkdir(parents=True)
    (static / "index.html").write_text(
        f'<base href="{FRONTEND_BASE_PLACEHOLDER}">',
        encoding="utf-8",
    )
    manifest = _manifest()
    storage = FrontendReleaseStorage(tmp_path / "browser")
    materialized = storage.materialize(
        source_root=source,
        registration=manifest.registration,
        package_revision=manifest.package_revision,
    )
    repeated = storage.materialize(
        source_root=source,
        registration=manifest.registration,
        package_revision=manifest.package_revision,
    )
    assert repeated.materialized_digest == materialized.materialized_digest
    published = FrontendManifest(
        package_id=manifest.package_id,
        package_revision=manifest.package_revision,
        source_commit_oid=manifest.source_commit_oid,
        source_digest=manifest.source_digest,
        registered_name=manifest.registered_name,
        static_root=manifest.static_root,
        materialized_digest=materialized.materialized_digest,
    )

    asset = storage.read(published, "settings/profile")

    assert asset.relative_path == "index.html"
    assert asset.spa_fallback is True
    assert f"/_rev/{manifest.package_revision}/".encode() in asset.content

    (materialized.root / "index.html").write_text("tampered", encoding="utf-8")
    with pytest.raises(FrontendCurrentUnavailable, match="digest"):
        storage.read(published, "")
    with pytest.raises(FrontendIntegrityError, match="different browser bytes"):
        storage.materialize(
            source_root=source,
            registration=manifest.registration,
            package_revision=manifest.package_revision,
        )
    assert (materialized.root / "index.html").read_text(encoding="utf-8") == "tampered"
