from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript, GetCapture, PostCapture
from webarchiver.script_loader import ScriptNotFoundError, load_script_module, resolve_script_for_url


@dataclass(slots=True)
class ScriptExecutionResult:
    script_path: str
    capture_id: int
    capture_kind: str
    script_id: int
    result: dict | None = None


class ScriptExecutionService:
    def execute_url(self, db: Session, url: str) -> ScriptExecutionResult:
        module = resolve_script_for_url(url)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == (module.__file__ or "")).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {module.__file__}")
        return self.execute_with_script(db, url=url, script_id=script.id)

    def execute_with_script(self, db: Session, *, url: str, script_id: int) -> ScriptExecutionResult:
        script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Unknown script id: {script_id}")
        module = load_script_module(script.script_path)
        result = module.capture_url(workspace_id=0, script_id=script.id, url=url)
        capture_kind = result.get("capture_kind")
        capture_id = result.get("capture_id")
        if not capture_kind or capture_id is None:
            raise ScriptNotFoundError("Script did not return required capture_id and capture_kind")
        return ScriptExecutionResult(
            script_path=module.__file__ or "",
            capture_id=int(capture_id),
            capture_kind=str(capture_kind),
            script_id=script.id,
            result=result,
        )

    def render_capture(self, db: Session, *, capture_kind: str, capture_id: int) -> str:
        if capture_kind == "get":
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
        else:
            capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
        if capture is None:
            raise ScriptNotFoundError(f"Capture not found: {capture_kind}:{capture_id}")
        script = db.query(CrawlerScript).filter(CrawlerScript.id == capture.script_id, CrawlerScript.is_active.is_(True)).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not found for capture: {capture_kind}:{capture_id}")
        module = load_script_module(script.script_path)
        return module.render_view(capture_id)
