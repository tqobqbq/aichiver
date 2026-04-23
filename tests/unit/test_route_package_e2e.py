from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.route_packages.registry import RoutePackageRegistry
from webarchiver.script_loader import load_script_module


def test_scripts_1_router_routes_article_to_detail() -> None:
    router = load_script_module("/root/projects/webarchiver/scripts/1/router.py")
    result = router.route_url("https://example.com/article/42")
    assert result is not None
    assert result.endswith("capture_detail.py")


def test_scripts_1_router_routes_root_to_listing() -> None:
    router = load_script_module("/root/projects/webarchiver/scripts/1/router.py")
    result = router.route_url("https://example.com/")
    assert result is not None
    assert result.endswith("capture_listing.py")


def test_scripts_1_router_routes_archive_to_listing() -> None:
    router = load_script_module("/root/projects/webarchiver/scripts/1/router.py")
    result = router.route_url("https://example.com/archive/2024")
    assert result is not None
    assert result.endswith("capture_listing.py")


def test_scripts_1_router_returns_none_for_unknown_path() -> None:
    router = load_script_module("/root/projects/webarchiver/scripts/1/router.py")
    result = router.route_url("https://example.com/unknown")
    assert result is None


def test_scripts_1_capture_scripts_are_loadable() -> None:
    detail = load_script_module("/root/projects/webarchiver/scripts/1/capture_detail.py")
    listing = load_script_module("/root/projects/webarchiver/scripts/1/capture_listing.py")
    assert callable(detail.capture_url)
    assert callable(listing.capture_url)


def test_execute_url_resolves_through_route_package_folder() -> None:
    from webarchiver.script_service import ScriptExecutionService

    service = ScriptExecutionService()
    db = MagicMock()

    apex_row = SimpleNamespace(id=3, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_row
    db.query.side_effect = [
        apex_query,
        MagicMock(
            filter=MagicMock(
                return_value=MagicMock(
                    one_or_none=MagicMock(return_value=SimpleNamespace(id=10, script_path="/scripts/1/capture_detail.py"))
                )
            )
        ),
    ]

    registry = RoutePackageRegistry({3: 1})
    expected = object()

    with patch("webarchiver.script_service._get_registry", return_value=registry):
        with patch.object(
            service,
            "execute_with_script",
            return_value=expected,
        ) as mock_exec:
            result = service.execute_url(db, "https://example.com/article/42")

    assert result is expected
    mock_exec.assert_called_once_with(db, url="https://example.com/article/42", script_id=10)
