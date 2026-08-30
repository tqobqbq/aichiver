from __future__ import annotations

from pathlib import Path
import sys

import pytest

from aichiver.site_ai.runtime.package_registry import (
    PackageContractError,
    PackageRegistry,
    PackageSnapshot,
)


def _package(
    root: Path,
    *,
    marker: str,
    revision: str,
    package_id: int,
    kind: str = "live",
    candidate_id: int | None = None,
) -> PackageSnapshot:
    root.mkdir()
    (root / "site.py").write_text(
        "class Handler:\n"
        f"    marker = {marker!r}\n"
        "    def can_admit_url(self, url): return True\n"
        "    def process_url(self, ctx, request): raise AssertionError\n"
        "    def render(self, ctx, url, capture): raise AssertionError\n"
        "HANDLER = Handler()\n",
        encoding="utf-8",
    )
    (root / "router.py").write_text(
        "from .site import HANDLER\n" "def route(ctx, url):\n" "    return HANDLER\n",
        encoding="utf-8",
    )
    (root / "lifecycle.py").write_text(
        "def prepare(ctx): return None\n" "def trial(ctx): return None\n",
        encoding="utf-8",
    )
    return PackageSnapshot(
        package_id=package_id,
        source=root,
        revision=revision,
        kind=kind,
        candidate_id=candidate_id,
    )


def test_registry_pins_first_live_snapshot_and_uses_relative_imports(
    tmp_path: Path,
) -> None:
    first = _package(
        tmp_path / "first",
        marker="first",
        revision="1" * 64,
        package_id=9,
    )
    second = _package(
        tmp_path / "second",
        marker="second",
        revision="2" * 64,
        package_id=9,
    )
    calls = 0

    def resolve(package_id: int) -> PackageSnapshot:
        nonlocal calls
        assert package_id == 9
        calls += 1
        return first if calls == 1 else second

    registry = PackageRegistry(resolve)
    loaded, canonical, handler = registry.route_for_url(
        package_id=9,
        ctx=object(),
        url="HTTPS://EXAMPLE.COM/path#fragment",
    )
    again = registry.pin_live(9)
    assert loaded is again
    assert handler.marker == "first"
    assert canonical == "https://example.com/path"
    assert calls == 1


def test_package_namespaces_do_not_collide(tmp_path: Path) -> None:
    left = _package(
        tmp_path / "left",
        marker="left",
        revision="3" * 64,
        package_id=-1,
    )
    right = _package(
        tmp_path / "right",
        marker="right",
        revision="4" * 64,
        package_id=2,
    )
    snapshots = {-1: left, 2: right}
    registry = PackageRegistry(snapshots.__getitem__)
    assert registry.pin_live(-1).namespace != registry.pin_live(2).namespace
    assert registry.pin_live(-1).router.route(None, "x").marker == "left"
    assert registry.pin_live(2).router.route(None, "x").marker == "right"


def test_registry_never_writes_bytecode_into_an_immutable_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = _package(
        tmp_path / "immutable",
        marker="immutable",
        revision="8" * 64,
        package_id=8,
    )
    monkeypatch.setattr(sys, "dont_write_bytecode", False)

    PackageRegistry(lambda _package_id: snapshot).pin_live(8)

    assert sys.dont_write_bytecode is False
    assert tuple(snapshot.source.rglob("__pycache__")) == ()


def test_candidate_namespace_is_distinct_from_live_namespace(tmp_path: Path) -> None:
    live = _package(
        tmp_path / "live",
        marker="live",
        revision="5" * 64,
        package_id=7,
    )
    candidate = _package(
        tmp_path / "candidate",
        marker="candidate",
        revision="5" * 64,
        package_id=7,
        kind="candidate",
        candidate_id=-8,
    )
    registry = PackageRegistry(lambda package_id: live)
    assert registry.pin_live(7).namespace != registry.pin_exact(candidate).namespace


def test_registry_requires_complete_router_and_lifecycle_contract(
    tmp_path: Path,
) -> None:
    root = tmp_path / "incomplete"
    root.mkdir()
    (root / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (root / "lifecycle.py").write_text("def prepare(ctx): pass\n", encoding="utf-8")
    snapshot = PackageSnapshot(package_id=1, source=root, revision="6" * 64)
    with pytest.raises(PackageContractError, match="trial"):
        PackageRegistry(lambda package_id: snapshot).pin_live(1)


def test_route_must_return_a_handler(tmp_path: Path) -> None:
    root = tmp_path / "none"
    root.mkdir()
    (root / "router.py").write_text(
        "def route(ctx, url): return None\n", encoding="utf-8"
    )
    (root / "lifecycle.py").write_text(
        "def prepare(ctx): pass\ndef trial(ctx): pass\n",
        encoding="utf-8",
    )
    snapshot = PackageSnapshot(package_id=1, source=root, revision="7" * 64)
    registry = PackageRegistry(lambda package_id: snapshot)
    with pytest.raises(PackageContractError, match="handler"):
        registry.route_for_url(
            package_id=1,
            ctx=object(),
            url="https://example.com/",
        )
