from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from webarchiver.script_runtime.loader import load_script_module
from webarchiver.site_ai.contracts import RecordSummary, RenderResult
from webarchiver.site_ai.site_packages import load_package_manifest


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
    module = _load_render_module(package_dir)
    fn = getattr(module, "get_record_by_url", None)
    if not callable(fn):
        raise SitePackageRuntimeError("site package render entrypoint must define get_record_by_url")
    payload = _call_entrypoint(fn, url, db=db, stage=stage)
    if not isinstance(payload, list):
        raise SitePackageRuntimeError("get_record_by_url must return a list")
    return [RecordSummary.model_validate(item) for item in payload]


def render_url(package_dir: str | Path, url: str, *, db: Any | None = None, stage: str | None = None) -> RenderResult:
    module = _load_render_module(package_dir)
    fn = getattr(module, "render_url", None)
    if not callable(fn):
        raise SitePackageRuntimeError("site package render entrypoint must define render_url")
    return RenderResult.model_validate(_call_entrypoint(fn, url, db=db, stage=stage))


def render_record(package_dir: str | Path, record_key: str, *, db: Any | None = None, stage: str | None = None) -> RenderResult:
    module = _load_render_module(package_dir)
    fn = getattr(module, "render_record", None)
    if not callable(fn):
        raise SitePackageRuntimeError("site package render entrypoint must define render_record")
    return RenderResult.model_validate(_call_entrypoint(fn, record_key, db=db, stage=stage))


def _load_render_module(package_dir: str | Path) -> Any:
    root = Path(package_dir).expanduser().resolve(strict=False)
    manifest = load_package_manifest(root)
    render_entrypoint = manifest.entrypoints.get("render")
    if not render_entrypoint:
        raise SitePackageRuntimeError("site package manifest missing render entrypoint")
    render_path = (root / render_entrypoint).resolve(strict=False)
    try:
        render_path.relative_to(root)
    except ValueError as exc:
        raise SitePackageRuntimeError("site package render entrypoint escapes package root") from exc
    return load_script_module(str(render_path))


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
