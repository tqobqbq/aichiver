"""Tests for RoutePackageRegistry."""

from unittest.mock import MagicMock, patch

from webarchiver.route_packages.registry import RoutePackageRegistry


def test_registry_returns_folder_id_for_configured_domain() -> None:
    registry = RoutePackageRegistry(initial_map={1: 100, 2: 200})
    assert registry.resolve(1) == 100
    assert registry.resolve(2) == 200


def test_registry_returns_none_for_unconfigured_domain() -> None:
    registry = RoutePackageRegistry(initial_map={1: 100})
    assert registry.resolve(999) is None


def test_registry_reload_updates_map() -> None:
    registry = RoutePackageRegistry(initial_map={1: 100})
    assert registry.resolve(1) == 100

    db = MagicMock()
    fake_map = {3: 300, 4: 400}
    with patch(
        "webarchiver.route_packages.repository.RoutePackageRepository"
    ) as MockRepo:
        MockRepo.return_value.load_active_map.return_value = fake_map
        registry.reload(db)
        MockRepo.assert_called_once_with(db)

    assert registry.resolve(1) is None
    assert registry.resolve(3) == 300
    assert registry.resolve(4) == 400
