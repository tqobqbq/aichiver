"""In-memory registry for apex_domain_id -> folder_id mapping."""

from __future__ import annotations

from sqlalchemy.orm import Session

_instance: RoutePackageRegistry | None = None


class RoutePackageRegistry:
    """Holds an in-memory map of apex domain IDs to folder IDs.

    Supports ``reload`` to refresh the map from the database via
    :class:`RoutePackageRepository`.
    """

    def __init__(self, initial_map: dict[int, int] | None = None) -> None:
        self._map: dict[int, int] = dict(initial_map or {})

    def resolve(self, apex_domain_id: int) -> int | None:
        """Return the folder_id for *apex_domain_id*, or ``None``."""
        return self._map.get(apex_domain_id)

    def reload(self, db: Session) -> None:
        """Replace the in-memory map with fresh data from the database."""
        from webarchiver.route_packages.repository import RoutePackageRepository

        repo = RoutePackageRepository(db)
        self._map = repo.load_active_map()


def _get_registry() -> RoutePackageRegistry:
    """Return the shared singleton registry, creating it on first call."""
    global _instance
    if _instance is None:
        _instance = RoutePackageRegistry()
    return _instance
