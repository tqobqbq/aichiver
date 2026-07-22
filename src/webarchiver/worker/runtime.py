from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import SessionLocal, bind_trial_schema, reset_trial_schema
from webarchiver.paths import site_package_dir_in
from webarchiver.script_runtime.binding import RecordedCapture, ScriptRuntime, bind_runtime
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.script_runtime.routing import RouteResolver
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest, WorkerResult


_CAPTURE_RESERVED_KEYS = {"script_id", "url", "discover"}


def _capture_payload(runtime: ScriptRuntime, returned: object) -> dict:
    """The capture outcome crosses the worker process boundary as a dict.

    Preference order matches execute_with_script: the runtime's RecordedCapture
    channel first, then a legacy dict return, else empty (stored nothing).
    """
    recorded = runtime.primary_capture()
    if recorded is not None:
        return dict(recorded.result)
    if isinstance(returned, RecordedCapture):
        payload = dict(returned.result)
        payload.setdefault("capture_kind", returned.kind)
        payload.setdefault("capture_id", returned.id)
        return payload
    if isinstance(returned, dict) and returned.get("capture_id") is not None:
        return returned
    return {}


def _validate_capture_identity(result: object) -> None:
    if not isinstance(result, dict):
        raise ValueError("trial capture returned invalid result")
    if not result.get("capture_kind") or result.get("capture_id") is None:
        raise ValueError("trial capture returned invalid result")


def run_capture(db: Session, request: CaptureRequest) -> WorkerResult:
    filtered_extra = {k: v for k, v in request.extra.items() if k not in _CAPTURE_RESERVED_KEYS}
    try:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == request.script_id).one()
        module = load_script_module(script.script_path)
        capture_fn = getattr(module, "capture_url")
        runtime = ScriptRuntime(
            db=db,
            script_id=request.script_id,
            script_path=script.script_path,
            scripts_root=get_script_root(),
            route_resolver=RouteResolver(get_script_root()),
            discovery_enabled=bool(request.discover),
        )
        with bind_runtime(runtime):
            returned = capture_fn(
                script_id=request.script_id,
                url=request.url,
                **filtered_extra,
            )
            if runtime.url_pool.flush(db):
                db.commit()
        return WorkerResult(ok=True, payload=_capture_payload(runtime, returned))
    except Exception as exc:
        return WorkerResult(ok=False, error=str(exc))


def run_trial_capture(request: TrialCaptureRequest) -> WorkerResult:
    filtered_extra = {k: v for k, v in request.extra.items() if k not in _CAPTURE_RESERVED_KEYS}
    token = None
    db = None
    try:
        token = bind_trial_schema(request.trial_schema_name)
        db = SessionLocal()
        package_root = site_package_dir_in(get_script_root(), request.package_script_id).resolve(strict=False)
        router_path = str(package_root / "router.py")
        router = load_script_module(router_path)
        routed_script_path = router.route_url(request.url)
        script_path = str(_resolve_routed_script_path(package_root, routed_script_path)) if routed_script_path else ""
        try:
            Path(script_path).relative_to(package_root)
        except ValueError:
            raise ScriptNotFoundError("Trial router selected script outside package")
        if Path(script_path).suffix != ".py":
            raise ScriptNotFoundError("Trial router selected non-Python script")
        if not script_path or script_path not in request.script_id_by_path:
            raise ScriptNotFoundError("Trial router selected unregistered package script")
        script_id = request.script_id_by_path[script_path]
        module = load_script_module(script_path)
        capture_fn = getattr(module, "capture_url")
        runtime = ScriptRuntime(
            db=db,
            script_id=script_id,
            script_path=script_path,
            scripts_root=get_script_root(),
            route_resolver=RouteResolver(get_script_root()),
            discovery_enabled=bool(request.discover),
        )
        with bind_runtime(runtime):
            returned = capture_fn(
                script_id=script_id,
                url=request.url,
                **filtered_extra,
            )
            if runtime.url_pool.flush(db):
                db.commit()
        _validate_capture_identity(_capture_payload(runtime, returned))
        return WorkerResult(ok=True, payload={})
    except Exception:
        return WorkerResult(ok=False, error="trial capture failed")
    finally:
        if db is not None:
            db.close()
        if token is not None:
            reset_trial_schema(token)


def _resolve_routed_script_path(package_root: Path, script_path: object) -> Path:
    raw = Path(str(script_path)).expanduser()
    return raw.resolve(strict=False) if raw.is_absolute() else (package_root / raw).resolve(strict=False)


def run_apply_schema(db: Session, request: ApplySchemaRequest) -> WorkerResult:
    try:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == request.script_id).one()
        module = load_script_module(script.script_path)
        apply_fn = getattr(module, "apply_schema")
        result = apply_fn(script_id=request.script_id)
        return WorkerResult(ok=True, payload=result)
    except Exception as exc:
        return WorkerResult(ok=False, error=str(exc))
