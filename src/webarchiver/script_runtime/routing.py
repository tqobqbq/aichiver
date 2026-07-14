from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.db.bootstrap import ensure_default_route_script_registration
from webarchiver.db.models import ApexDomain, CrawlerScript
from webarchiver.paths import site_package_dir_in
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.loader import ScriptNotFoundError, load_script_module
from webarchiver.script_runtime.url_pool import TimedLruCache
from webarchiver.site_ai.routing import (
    DEFAULT_ROUTE_SCRIPT_ID,
    normalize_route_script_id,
    route_script_id_for_apex,
)


@dataclass(frozen=True, slots=True)
class RoutedScript:
    route_script_id: int
    script_id: int
    script_path: Path
    module: ModuleType


class RouteResolver:
    def __init__(
        self,
        scripts_root: str | Path,
        *,
        module_loader: Callable[[str], ModuleType] = load_script_module,
        default_script_registrar=ensure_default_route_script_registration,
        cache_ttl_seconds: float = 5.0,
    ) -> None:
        self.scripts_root = Path(scripts_root).expanduser().resolve(strict=False)
        self.module_loader = module_loader
        self.default_script_registrar = default_script_registrar
        self._folder_cache: TimedLruCache[str, int] = TimedLruCache(
            max_entries=4096,
            max_bytes=262_144,
            ttl_seconds=cache_ttl_seconds,
        )

    def resolve(
        self,
        db: Session,
        url: str,
        *,
        route_script_id: int | None = None,
    ) -> RoutedScript:
        folder_id = self._folder_id(db, url, route_script_id)
        script_path = self.resolve_path(url, folder_id)
        script = self._registered_script(db, folder_id, script_path)
        return RoutedScript(
            route_script_id=folder_id,
            script_id=int(script.id),
            script_path=script_path,
            module=self.module_loader(str(script_path)),
        )

    def resolve_path(self, url: str, route_script_id: int) -> Path:
        folder_id = normalize_route_script_id(route_script_id)
        package_root = site_package_dir_in(self.scripts_root, folder_id).resolve(strict=False)
        router = self.module_loader(str(package_root / "router.py"))
        route_url = getattr(router, "route_url", None)
        if not callable(route_url):
            raise ScriptNotFoundError(f"Route folder {folder_id} router.py must define route_url")
        selected = route_url(url)
        if not isinstance(selected, str) or not selected.strip():
            raise ScriptNotFoundError(f"Route folder {folder_id} did not select a script")
        return self._resolve_package_path(package_root, selected)

    def _folder_id(self, db: Session, url: str, explicit: int | None) -> int:
        if explicit is not None:
            return normalize_route_script_id(explicit)
        apex = extract_apex_domain(url)
        cached = self._folder_cache.get(apex)
        if cached is not None:
            return cached
        row = (
            db.query(ApexDomain)
            .filter(ApexDomain.apex_hostname == apex, ApexDomain.is_deleted.is_(False))
            .one_or_none()
        )
        folder_id = route_script_id_for_apex(row) if row is not None else DEFAULT_ROUTE_SCRIPT_ID
        self._folder_cache.put(apex, folder_id)
        return folder_id

    @staticmethod
    def _resolve_package_path(package_root: Path, selected: str) -> Path:
        raw = Path(selected).expanduser()
        path = raw.resolve(strict=False) if raw.is_absolute() else (package_root / raw).resolve(strict=False)
        try:
            path.relative_to(package_root)
        except ValueError as exc:
            raise ScriptNotFoundError("Route folder selected script outside package") from exc
        if path.suffix != ".py":
            raise ScriptNotFoundError("Route folder selected non-Python script")
        return path

    def _registered_script(self, db: Session, folder_id: int, script_path: Path) -> CrawlerScript:
        script = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.script_path == str(script_path))
            .one_or_none()
        )
        canonical_default = (
            site_package_dir_in(self.scripts_root, DEFAULT_ROUTE_SCRIPT_ID) / "0.py"
        ).resolve(strict=False)
        if script is None and folder_id == DEFAULT_ROUTE_SCRIPT_ID and script_path == canonical_default:
            script = self.default_script_registrar(db, self.scripts_root)
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for routed path: {script_path}")
        return script


__all__ = ["RouteResolver", "RoutedScript"]
