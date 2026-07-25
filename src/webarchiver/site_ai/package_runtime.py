from __future__ import annotations

import inspect
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.session import (
    bind_script_controlled_session,
    rollback_only_savepoint,
)
from webarchiver.script_runtime.binding import ScriptRuntime, bind_runtime
from webarchiver.script_runtime.loader import get_script_root
from webarchiver.script_runtime.loader import load_script_module
from webarchiver.script_runtime.routing import RouteResolver
from webarchiver.site_ai.contracts import RecordSummary, RenderResult
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_crawlers import (
    manifest_crawler_for_script,
    registered_crawler_for_manifest,
)
from webarchiver.site_ai.package_lineage import load_package_manifest


class SitePackageRuntimeError(RuntimeError):
    pass


def package_dir_from_script_path(script_path: str | Path) -> Path:
    path = Path(script_path).expanduser().resolve(strict=False)
    candidates = [path.parent, *path.parents]
    for candidate in candidates:
        if (candidate / "manifest.json").exists():
            return candidate
    raise SitePackageRuntimeError(f"site package manifest not found for script path: {script_path}")


def get_record_by_url(package_dir: str | Path, url: str, *, db: Any | None = None, stage: str | None = None) -> list[RecordSummary]:
    module, registered, routed_path = _load_routed_module(package_dir, url, db=db, stage=stage)
    fn = getattr(module, "get_record_by_url", None)
    if not callable(fn):
        raise SitePackageRuntimeError("routed site package script must define get_record_by_url")
    payload = _call_bound(fn, url, db=db, stage=stage, registered=registered, routed_path=routed_path)
    if not isinstance(payload, list):
        raise SitePackageRuntimeError("get_record_by_url must return a list")
    return [RecordSummary.model_validate(item) for item in payload]


def render_url(package_dir: str | Path, url: str, *, db: Any | None = None, stage: str | None = None) -> RenderResult:
    module, registered, routed_path = _load_routed_module(package_dir, url, db=db, stage=stage)
    fn = getattr(module, "render_url", None)
    if not callable(fn):
        raise SitePackageRuntimeError("routed site package script must define render_url")
    boundary = rollback_only_savepoint(db) if isinstance(db, Session) else nullcontext()
    commit_guard = (
        bind_script_controlled_session(db)
        if isinstance(db, Session)
        else nullcontext()
    )
    with boundary, commit_guard:
        return RenderResult.model_validate(
            _call_bound(
                fn,
                url,
                db=db,
                stage=stage,
                registered=registered,
                routed_path=routed_path,
            )
        )


def _load_routed_module(
    package_dir: str | Path,
    url: str,
    *,
    db: Any | None,
    stage: str | None,
) -> tuple[Any, Any | None, Path]:
    root = Path(package_dir).expanduser().resolve(strict=False)
    guard = nullcontext()
    if stage == "production":
        try:
            route_script_id = int(root.name)
        except (TypeError, ValueError):
            route_script_id = None
        if route_script_id is not None:
            from webarchiver.application.plan_process import package_route_read_guard

            guard = package_route_read_guard(root, route_script_id, db=db)
    with guard:
        return _load_routed_module_unlocked(root, url, db=db, stage=stage)


def _load_routed_module_unlocked(
    root: Path,
    url: str,
    *,
    db: Any | None,
    stage: str | None,
) -> tuple[Any, Any | None, Path]:
    manifest = load_package_manifest(root)
    router_entrypoint = manifest.entrypoints.get("router")
    if not router_entrypoint:
        raise SitePackageRuntimeError("site package manifest missing router entrypoint")
    router_path = (root / router_entrypoint).resolve(strict=False)
    try:
        router_path.relative_to(root)
    except ValueError as exc:
        raise SitePackageRuntimeError("site package router entrypoint escapes package root") from exc
    router = load_script_module(str(router_path))
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        raise SitePackageRuntimeError("site package router must define route_url")
    script_path = route_url(url)
    if not isinstance(script_path, str) or not script_path.strip():
        raise SitePackageRuntimeError("site package router did not select a script")
    routed_path = _resolve_routed_script_path(root, script_path)
    try:
        routed_path.relative_to(root)
    except ValueError as exc:
        raise SitePackageRuntimeError("site package router selected a script outside the package root") from exc
    if routed_path.suffix != ".py":
        raise SitePackageRuntimeError("site package router selected a non-Python script")
    try:
        crawler = manifest_crawler_for_script(root, routed_path, manifest=manifest)
        registered = (
            registered_crawler_for_manifest(db, package_dir=root, crawler=crawler)
            if db is not None
            else None
        )
    except SitePackageError as exc:
        raise SitePackageRuntimeError(str(exc)) from exc
    if stage == "production" and registered is not None:
        if registered.status != ScriptStatus.ACTIVE or not registered.is_active:
            raise SitePackageRuntimeError("production manifest crawler is not active")
    return load_script_module(str(routed_path)), registered, routed_path


def _resolve_routed_script_path(root: Path, script_path: str) -> Path:
    raw = Path(script_path).expanduser()
    return raw.resolve(strict=False) if raw.is_absolute() else (root / raw).resolve(strict=False)


def _call_entrypoint(fn: Any, value: str, *, db: Any | None, stage: str | None) -> Any:
    kwargs: dict[str, object] = {}
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        parameters = {}
    if db is not None and "db" in parameters:
        kwargs["db"] = db
    if stage is not None and "stage" in parameters:
        kwargs["stage"] = stage
    return fn(value, **kwargs)


def _call_bound(
    fn: Any,
    value: str,
    *,
    db: Any | None,
    stage: str | None,
    registered: Any | None,
    routed_path: Path,
) -> Any:
    if db is None or registered is None:
        return _call_entrypoint(fn, value, db=db, stage=stage)
    root = get_script_root()
    runtime = ScriptRuntime(
        db=db,
        script_id=int(registered.id),
        script_path=str(routed_path),
        scripts_root=root,
        route_resolver=RouteResolver(root),
    )
    with bind_runtime(runtime):
        return _call_entrypoint(fn, value, db=db, stage=stage)
