"""Tests for RoutePackageRegistry."""

from threading import RLock
from unittest.mock import MagicMock, patch

from webarchiver.route_packages.registry import RoutePackageRegistry, RoutePackageSelection


def test_registry_returns_folder_id_for_configured_domain() -> None:
    selection_a = RoutePackageSelection(package_id=10, folder_id=100, status="active")
    selection_b = RoutePackageSelection(package_id=20, folder_id=200, status="active")
    registry = RoutePackageRegistry(initial_map={1: selection_a, 2: selection_b})
    assert registry.resolve(1) == selection_a
    assert registry.resolve(2) == selection_b


def test_registry_returns_none_for_unconfigured_domain() -> None:
    registry = RoutePackageRegistry(initial_map={1: RoutePackageSelection(package_id=10, folder_id=100, status="active")})
    assert registry.resolve(999) is None


def test_registry_has_reentrant_lock_for_map_access() -> None:
    registry = RoutePackageRegistry(initial_map={1: RoutePackageSelection(package_id=10, folder_id=100, status="active")})
    assert registry._lock.__class__ is RLock().__class__


def test_registry_reload_updates_map() -> None:
    selection = RoutePackageSelection(package_id=10, folder_id=100, status="active")
    registry = RoutePackageRegistry(initial_map={1: selection})
    assert registry.resolve(1) == selection

    db = MagicMock()
    fake_map = {
        3: RoutePackageSelection(package_id=30, folder_id=300, status="active"),
        4: RoutePackageSelection(package_id=40, folder_id=400, status="active"),
    }
    with patch(
        "webarchiver.route_packages.repository.RoutePackageRepository"
    ) as MockRepo:
        MockRepo.return_value.load_runtime_map.return_value = fake_map
        registry.reload(db)
        MockRepo.assert_called_once_with(db)

    assert registry.resolve(1) is None
    assert registry.resolve(3) == fake_map[3]
    assert registry.resolve(4) == fake_map[4]


def test_registry_resolve_reads_map_under_lock() -> None:
    selection = RoutePackageSelection(package_id=10, folder_id=100, status="active")
    registry = RoutePackageRegistry(initial_map={1: selection})
    lock = MagicMock()
    registry._lock = lock

    result = registry.resolve(1)

    lock.__enter__.assert_called_once()
    lock.__exit__.assert_called_once()
    assert result == selection


def test_registry_reload_replaces_map_under_lock() -> None:
    registry = RoutePackageRegistry(initial_map={1: RoutePackageSelection(package_id=10, folder_id=100, status="active")})
    lock = MagicMock()
    registry._lock = lock

    db = MagicMock()
    fake_map = {3: RoutePackageSelection(package_id=30, folder_id=300, status="active")}
    with patch("webarchiver.route_packages.repository.RoutePackageRepository") as MockRepo:
        MockRepo.return_value.load_runtime_map.return_value = fake_map
        registry.reload(db)

    MockRepo.assert_called_once_with(db)
    lock.__enter__.assert_called_once()
    lock.__exit__.assert_called_once()
    assert registry.resolve(3) == fake_map[3]


def test_registry_resolves_runtime_selection() -> None:
    selection = RoutePackageSelection(package_id=5, folder_id=10, status="trial")
    registry = RoutePackageRegistry({3: selection})

    assert registry.resolve(3) == selection
    assert registry.resolve(99) is None
