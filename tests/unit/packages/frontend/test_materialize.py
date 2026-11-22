from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.packages.frontend.materialize import (
    FRONTEND_BASE_PLACEHOLDER,
    FrontendRegistrationIdentity,
    FrontendReleaseError,
    materialize_frontend,
    resolve_frontend_asset,
)


@pytest.mark.parametrize("static_root", [".", "frontend"])
def test_materialization_substitutes_exact_base_and_supports_spa(
    tmp_path: Path, static_root: str,
) -> None:
    source = tmp_path / "source"
    static = source / static_root
    static.mkdir(parents=True)
    (static / "index.html").write_text(
        f'<base href="{FRONTEND_BASE_PLACEHOLDER}">', encoding="utf-8"
    )
    (static / "asset.bin").write_bytes(b"payload")
    registration = FrontendRegistrationIdentity("console", static_root)
    revision = "d" * 40
    release = tmp_path / "release"
    materialize_frontend(
        source_root=source,
        registration=registration,
        package_revision=revision,
        destination=tmp_path / "release",
    )
    expected_base = f"/frontend/console/_rev/{revision}/"
    assert expected_base in (release / "index.html").read_text(encoding="utf-8")
    assert resolve_frontend_asset(release, "asset.bin") == release / "asset.bin"
    assert resolve_frontend_asset(release, "settings/profile") == release / "index.html"
    assert resolve_frontend_asset(release, ".") == release / "index.html"


def test_materialization_preserves_navigation_and_asset_urls(
    tmp_path: Path,
) -> None:
    static = tmp_path / "source" / "frontend"
    static.mkdir(parents=True)
    files = {
        "index.html": (
            '<a href="/archive">Archive</a>'
            '<a href="https://example.org/">Source</a>'
            '<script src="/assets/app.js"></script>'
            '<link href="https://cdn.example/app.css" rel="stylesheet">'
        ),
        "app.js": '''const help = '<a href="/help">Help</a>';''',
        "app.css": "body { background: url(/assets/background.png) }",
        "config.json": '''{"markup":"<a href='/help'>Help</a>"}''',
    }
    for name, content in files.items():
        (static / name).write_text(content, encoding="utf-8")

    release = tmp_path / "release"
    materialize_frontend(
        source_root=tmp_path / "source",
        registration=FrontendRegistrationIdentity("console", "frontend"),
        package_revision="a" * 40,
        destination=tmp_path / "release",
    )

    for name, content in files.items():
        assert (release / name).read_text(encoding="utf-8") == content


def test_materialization_requires_a_root_index(tmp_path: Path) -> None:
    static = tmp_path / "source" / "frontend"
    static.mkdir(parents=True)
    (static / "app.js").write_text("export {};", encoding="utf-8")

    with pytest.raises(FrontendReleaseError, match="index.html"):
        materialize_frontend(
            source_root=tmp_path / "source",
            registration=FrontendRegistrationIdentity("console", "frontend"),
            package_revision="a" * 40,
            destination=tmp_path / "release",
        )


@pytest.mark.parametrize("reserved", ["_rev", "_action"])
def test_materialization_rejects_reserved_top_level_paths(
    tmp_path: Path,
    reserved: str,
) -> None:
    static = tmp_path / "source" / "frontend"
    (static / reserved).mkdir(parents=True)
    (static / "index.html").write_text("ok", encoding="utf-8")
    with pytest.raises(FrontendReleaseError, match="reserved"):
        materialize_frontend(
            source_root=tmp_path / "source",
            registration=FrontendRegistrationIdentity("console", "frontend"),
            package_revision="a" * 40,
            destination=tmp_path / "release",
        )


def test_static_resolution_rejects_traversal_and_reserved_paths(tmp_path: Path) -> None:
    root = tmp_path / "release"
    root.mkdir()
    (root / "index.html").write_text("ok", encoding="utf-8")
    for path in ("../outside", "a/../index.html", "_rev/x"):
        with pytest.raises(FrontendReleaseError):
            resolve_frontend_asset(root, path)
