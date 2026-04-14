from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic

from webarchiver.settings import get_settings


def _default_ttl_seconds() -> float:
    return get_settings().route_cache_ttl_seconds


@dataclass
class RouteCache:
    ttl_seconds: float = field(default_factory=_default_ttl_seconds)
    _routes: dict[str, dict[str, object]] = field(default_factory=dict)
    _loaded_at: float = 0.0

    def snapshot(self) -> dict[str, dict[str, object]]:
        return dict(self._routes)

    def replace(self, routes: dict[str, dict[str, object]]) -> None:
        self._routes = dict(routes)
        self._loaded_at = monotonic()

    def expired(self) -> bool:
        return not self._loaded_at or (monotonic() - self._loaded_at) >= self.ttl_seconds

    def get(self, apex_domain: str) -> dict[str, object] | None:
        return self._routes.get(apex_domain)
