from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import struct

import pytest

from aichiver.site_ai.extensions.frontend import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
    FrontendReleaseError,
    frontend_revision_token,
    materialize_frontend,
    resolve_frontend_asset,
)


def _frame(value: bytes) -> bytes:
    return struct.pack("!I", len(value)) + value


def test_revision_token_uses_the_frozen_length_prefixed_codec() -> None:
    registration = FrontendRegistrationIdentity("console", "frontend/dist")
    commit = "a" * 40
    digest = "b" * 64
    nested = b"".join(
        (_frame(b"frontend"), _frame(b"console"), _frame(b"frontend/dist"))
    )
    payload = b"".join(
        (
            _frame(b"site-ai-frontend-revision-v1"),
            _frame(b"-7"),
            _frame(commit.encode()),
            _frame(digest.encode()),
            _frame(nested),
        )
    )
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=").decode()
    )
    assert (
        frontend_revision_token(
            package_id=-7,
            source_commit_oid=commit,
            source_digest=digest,
            registration=registration,
        )
        == expected
    )
    assert len(expected) == 43


def test_tombstone_revision_has_a_distinct_identity() -> None:
    common = {
        "package_id": 0,
        "source_commit_oid": None,
        "source_digest": "c" * 64,
    }
    assert frontend_revision_token(
        **common, registration=None
    ) != frontend_revision_token(
        **common,
        registration=FrontendRegistrationIdentity("none", "frontend"),
    )


def test_materialization_substitutes_exact_base_and_supports_spa(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    static = source / "frontend"
    static.mkdir(parents=True)
    (static / "index.html").write_text(
        f'<base href="{FRONTEND_BASE_PLACEHOLDER}">', encoding="utf-8"
    )
    (static / "asset.bin").write_bytes(b"payload")
    registration = FrontendRegistrationIdentity("console", "frontend")
    revision = frontend_revision_token(
        package_id=1,
        source_commit_oid="d" * 40,
        source_digest="e" * 64,
        registration=registration,
    )
    release = materialize_frontend(
        source_root=source,
        registration=registration,
        package_revision=revision,
        destination=tmp_path / "release",
    )
    expected_base = f"/frontend/console/_rev/{revision}/"
    assert expected_base in (release.root / "index.html").read_text(encoding="utf-8")
    assert resolve_frontend_asset(release.root, "asset.bin").read_bytes() == b"payload"
    assert resolve_frontend_asset(release.root, "settings/profile").name == "index.html"


@pytest.mark.parametrize(
    "markup",
    (
        '<script src="/assets/app.js"></script>',
        '<link href="https://cdn.example/app.css" rel="stylesheet">',
        "<style>body { background: url(/assets/background.png) }</style>",
    ),
)
def test_materialization_rejects_unrevisioned_absolute_assets(
    tmp_path: Path,
    markup: str,
) -> None:
    static = tmp_path / "source" / "frontend"
    static.mkdir(parents=True)
    (static / "index.html").write_text(markup, encoding="utf-8")

    with pytest.raises(FrontendReleaseError, match="unrevisioned absolute"):
        materialize_frontend(
            source_root=tmp_path / "source",
            registration=FrontendRegistrationIdentity("console", "frontend"),
            package_revision="A" * 43,
            destination=tmp_path / "release",
        )


def test_materialization_requires_a_root_index(tmp_path: Path) -> None:
    static = tmp_path / "source" / "frontend"
    static.mkdir(parents=True)
    (static / "app.js").write_text("export {};", encoding="utf-8")

    with pytest.raises(FrontendReleaseError, match="index.html"):
        materialize_frontend(
            source_root=tmp_path / "source",
            registration=FrontendRegistrationIdentity("console", "frontend"),
            package_revision="A" * 43,
            destination=tmp_path / "release",
        )


@pytest.mark.parametrize("reserved", ["_rev", "_action"])
def test_materialization_rejects_reserved_top_level_paths(
    tmp_path: Path,
    reserved: str,
) -> None:
    static = tmp_path / "source" / "frontend"
    (static / reserved).mkdir(parents=True)
    with pytest.raises(FrontendReleaseError, match="reserved"):
        materialize_frontend(
            source_root=tmp_path / "source",
            registration=FrontendRegistrationIdentity("console", "frontend"),
            package_revision="A" * 43,
            destination=tmp_path / "release",
        )


def test_static_resolution_rejects_traversal_and_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "release"
    root.mkdir()
    (root / "index.html").write_text("ok", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.write_text("secret", encoding="utf-8")
    (root / "escape").symlink_to(outside)
    with pytest.raises(FrontendReleaseError):
        resolve_frontend_asset(root, "../outside")
    with pytest.raises(FrontendReleaseError, match="symlink"):
        resolve_frontend_asset(root, "escape")
