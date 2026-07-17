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
from webarchiver.site_ai.routing import (
    DEFAULT_ROUTE_SCRIPT_ID,
    normalize_route_script_id,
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
        # Kept as a constructor compatibility argument. Apex -> package routing
        # is intentionally not cached: a committed route_script_id change must
        # affect the next routing decision, including on a long-lived resolver.
        _ = cache_ttl_seconds

    def resolve(
        self,
        db: Session,
        url: str,
        *,
        route_script_id: int | None = None,
    ) -> RoutedScript:
        folder_id = self._folder_id(db, url, route_script_id)
        package_root = site_package_dir_in(self.scripts_root, folder_id).resolve(strict=False)
        from webarchiver.application.plan_process import package_route_read_guard

        with package_route_read_guard(package_root, folder_id, db=db):
            script_path = self._resolve_path_unlocked(url, folder_id, package_root)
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
        from webarchiver.application.plan_process import package_route_read_guard

        with package_route_read_guard(package_root, folder_id):
            return self._resolve_path_unlocked(url, folder_id, package_root)

    def _resolve_path_unlocked(self, url: str, folder_id: int, package_root: Path) -> Path:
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
        route_script_id = (
            db.query(ApexDomain.route_script_id)
            .filter(ApexDomain.apex_hostname == apex, ApexDomain.is_deleted.is_(False))
            .scalar()
        )
        return normalize_route_script_id(
            route_script_id if route_script_id is not None else DEFAULT_ROUTE_SCRIPT_ID
        )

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
