from __future__ import annotations

from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import SessionLocal, bind_trial_schema, reset_trial_schema
from webarchiver.paths import site_package_dir_in
from webarchiver.replay.urlkey_index import (
    ReplayCaptureIdentityMismatchError,
    ReplayUrlkeyIndexPersistenceError,
    replay_urlkey_capture_index_is_persisted,
)
from webarchiver.script_runtime.binding import (
    PLATFORM_STORE_RECEIPT,
    ScriptRuntime,
    bind_runtime,
    commit_runtime_unit_of_work,
    normalize_capture_id,
)
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.script_runtime.result_envelope import project_capture_result
from webarchiver.script_runtime.routing import RouteResolver
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest, WorkerResult


_CAPTURE_RESERVED_KEYS = {"script_id", "url", "discover"}
_CAPTURE_SCHEMA_VERSION = 1
_CAPTURE_IDENTITY_ERROR_PREFIX = "capture_identity_mismatch:"
_CAPTURE_PERSISTENCE_ERROR_PREFIX = "replay_persistence_failed:"


def _capture_payload(
    runtime: ScriptRuntime,
    *,
    expected_url: str,
) -> dict:
    """Build the single versioned worker envelope from the runtime channel."""

    recorded = runtime.primary_capture()
    if recorded is None:
        return {"schema_version": _CAPTURE_SCHEMA_VERSION, "capture": None}
    if recorded.persistence_receipt != PLATFORM_STORE_RECEIPT:
        raise ReplayUrlkeyIndexPersistenceError(
            "runtime capture is missing its platform store receipt"
        )
    capture_kind = recorded.kind
    capture_id = normalize_capture_id(recorded.id)
    if (
        not isinstance(capture_kind, str)
        or capture_kind not in {"get", "post"}
        or capture_id is None
    ):
        raise ReplayCaptureIdentityMismatchError(
            "runtime capture returned an invalid capture identity"
        )

    is_platform_store = runtime.persistence_uow.contains_platform_store(
        capture_kind,
        capture_id,
    )
    try:
        is_persisted = replay_urlkey_capture_index_is_persisted(
            runtime.db,
            capture_kind=capture_kind,
            capture_id=capture_id,
            expected_url=expected_url,
        )
    except ReplayCaptureIdentityMismatchError:
        raise
    except ReplayUrlkeyIndexPersistenceError:
        raise
    except SQLAlchemyError as exc:
        raise ReplayUrlkeyIndexPersistenceError(
            "runtime capture persistence verification failed"
        ) from exc
    if not is_persisted:
        persistence_mode = "store" if is_platform_store else "reuse"
        raise ReplayUrlkeyIndexPersistenceError(
            f"runtime {persistence_mode} capture is missing its Capture+Replay proof: "
            f"{capture_kind}:{capture_id}"
        )

    evidence_source = dict(recorded.result) if isinstance(recorded.result, dict) else {}
    evidence_source["reused"] = not is_platform_store
    evidence = project_capture_result(
        evidence_source,
        trusted_capture_kind=capture_kind,
        trusted_capture_id=capture_id,
        trusted_saved_record_count=None,
    )
    evidence.pop("capture_kind", None)
    evidence.pop("capture_id", None)
    return {
        "schema_version": _CAPTURE_SCHEMA_VERSION,
        "capture": {
            "kind": capture_kind,
            "id": capture_id,
            "evidence": evidence,
        },
    }


def run_capture(db: Session, request: CaptureRequest) -> WorkerResult:
    filtered_extra = {k: v for k, v in request.extra.items() if k not in _CAPTURE_RESERVED_KEYS}
    root_settlement_started = False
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
            capture_fn(
                script_id=request.script_id,
                url=request.url,
                **filtered_extra,
            )
            runtime.url_pool.flush(db)
            payload = _capture_payload(runtime, expected_url=request.url)
            root_settlement_started = True
            commit_runtime_unit_of_work(db, runtime)
        return WorkerResult(ok=True, payload=payload)
    except ReplayCaptureIdentityMismatchError as exc:
        rollback = getattr(db, "rollback", None)
        if not root_settlement_started and callable(rollback):
            rollback()
        return WorkerResult(
            ok=False,
            error=(
                _CAPTURE_IDENTITY_ERROR_PREFIX
                + (str(exc) or type(exc).__name__)
            )[:1000],
        )
    except (ReplayUrlkeyIndexPersistenceError, SQLAlchemyError) as exc:
        rollback = getattr(db, "rollback", None)
        if not root_settlement_started and callable(rollback):
            rollback()
        return WorkerResult(
            ok=False,
            error=(
                _CAPTURE_PERSISTENCE_ERROR_PREFIX
                + (str(exc) or type(exc).__name__)
            )[:1000],
        )
    except Exception as exc:
        rollback = getattr(db, "rollback", None)
        if not root_settlement_started and callable(rollback):
            rollback()
        return WorkerResult(ok=False, error=(str(exc) or type(exc).__name__)[:1000])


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
            capture_fn(
                script_id=script_id,
                url=request.url,
                **filtered_extra,
            )
            runtime.url_pool.flush(db)
            payload = _capture_payload(runtime, expected_url=request.url)
            if payload["capture"] is None:
                raise ValueError("trial capture did not record a runtime capture")
            commit_runtime_unit_of_work(db, runtime)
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
        return WorkerResult(ok=False, error=(str(exc) or type(exc).__name__)[:1000])
