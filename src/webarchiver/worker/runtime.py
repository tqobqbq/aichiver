from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import bind_trial_schema, reset_trial_schema
from webarchiver.script_loader import load_script_module
from webarchiver.worker.contracts import ApplySchemaRequest, CaptureRequest, TrialCaptureRequest, WorkerResult


_CAPTURE_RESERVED_KEYS = {"workspace_id", "script_id", "url"}


def run_capture(db: Session, request: CaptureRequest) -> WorkerResult:
    filtered_extra = {k: v for k, v in request.extra.items() if k not in _CAPTURE_RESERVED_KEYS}
    try:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == request.script_id).one()
        module = load_script_module(script.script_path)
        capture_fn = getattr(module, "capture_url")
        result = capture_fn(
            workspace_id=0,
            script_id=request.script_id,
            url=request.url,
            **filtered_extra,
        )
        return WorkerResult(ok=True, payload=result)
    except Exception as exc:
        return WorkerResult(ok=False, error=str(exc))


def run_trial_capture(request: TrialCaptureRequest) -> WorkerResult:
    filtered_extra = {k: v for k, v in request.extra.items() if k not in _CAPTURE_RESERVED_KEYS}
    token = None
    try:
        token = bind_trial_schema(request.trial_schema_name)
        module = load_script_module(request.script_path)
        capture_fn = getattr(module, "capture_url")
        result = capture_fn(
            workspace_id=0,
            script_id=request.script_id,
            url=request.url,
            **filtered_extra,
        )
        return WorkerResult(ok=True, payload={})
    except Exception as exc:
        return WorkerResult(ok=False, error="trial capture failed")
    finally:
        if token is not None:
            reset_trial_schema(token)


def run_apply_schema(db: Session, request: ApplySchemaRequest) -> WorkerResult:
    try:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == request.script_id).one()
        module = load_script_module(script.script_path)
        apply_fn = getattr(module, "apply_schema")
        result = apply_fn(workspace_id=0, script_id=request.script_id)
        return WorkerResult(ok=True, payload=result)
    except Exception as exc:
        return WorkerResult(ok=False, error=str(exc))
