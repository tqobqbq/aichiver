"""In-memory registry for apex_domain_id -> route package selection mapping."""

from __future__ import annotations

from dataclasses import dataclass
from threading import RLock

from sqlalchemy.orm import Session

_instance: RoutePackageRegistry | None = None


@dataclass(frozen=True, slots=True)
class RoutePackageSelection:
    package_id: int
    folder_id: int
    status: str

    def __str__(self) -> str:
        return str(self.folder_id)


class RoutePackageRegistry:
    """Holds an in-memory map of apex domain IDs to runtime package selections.

    Supports ``reload`` to refresh the map from the database via
    :class:`RoutePackageRepository`.
    """

    def __init__(self, initial_map: dict[int, RoutePackageSelection] | None = None) -> None:
        self._map: dict[int, RoutePackageSelection] = dict(initial_map or {})
        self._lock = RLock()

    def resolve(self, apex_domain_id: int) -> RoutePackageSelection | None:
        """Return the route package selection for *apex_domain_id*, or ``None``."""
        with self._lock:
            return self._map.get(apex_domain_id)

    def reload(self, db: Session) -> None:
        """Replace the in-memory map with fresh data from the database."""
        from webarchiver.route_packages.repository import RoutePackageRepository

        repo = RoutePackageRepository(db)
        fresh_map = repo.load_runtime_map()
        with self._lock:
            self._map = fresh_map


def _get_registry() -> RoutePackageRegistry:
    """Return the shared singleton registry, creating it on first call."""
    global _instance
    if _instance is None:
        _instance = RoutePackageRegistry()
    return _instance
