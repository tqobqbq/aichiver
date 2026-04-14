from __future__ import annotations

from pathlib import Path
from urllib.parse import urljoin

from selectolax.parser import HTMLParser

from webarchiver.db.enums import CaptureStatus, FrontierStatus, TriggerType
from webarchiver.db.models import CrawlFrontier, GetArtifact, GetCapture, PostCapture
from webarchiver.db.session import SessionLocal
from webarchiver.domain_stats import record_domain_success
from webarchiver.script_context import ScriptContext


class BaselineCrawlerScript:
    script_tables = ["baseline_records"]

    def simulate_schema(self, workspace_id: int, script_id: int) -> dict:
        _ = workspace_id
        _ = script_id
        return {"mode": "simulate", "tables": self.script_tables, "status": "ok"}

    def apply_schema(self, workspace_id: int, script_id: int) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, workspace_id=workspace_id, script_id=script_id)
            script = ctx.get_script()
            if script is None:
                return {"mode": "apply", "status": "script-not-found"}
            return {
                "mode": "apply",
                "status": "allowed" if ctx.can_enable_real_ddl() else "pending-trials-or-review",
                "tables": self.script_tables,
            }
        finally:
            db.close()

    def capture_transport(self, url: str):  # pragma: no cover - interface hook
        raise NotImplementedError

    def discovered_priority(self, attr: str, absolute_url: str) -> int:
        if attr == "href":
            return 50
        if attr == "src":
            return 25
        return 20

    def capture_url(self, workspace_id: int, script_id: int, url: str, **kwargs) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, workspace_id=workspace_id, script_id=script_id)
            capture_result = self.capture_transport(url)
            url_row = ctx.get_or_create_url(url, method_name="get")
            response_bytes = capture_result.raw_bytes or (capture_result.html or capture_result.text_content or "").encode("utf-8")
            artifact = ctx.store_get_artifact(response_bytes, capture_result.content_type)
            capture = GetCapture(
                workspace_id=workspace_id,
                url_id=url_row.id,
                script_id=script_id,
                artifact_id=artifact.id,
                trigger_type=TriggerType.SEED,
                status=CaptureStatus.COMPLETED,
                http_status=capture_result.status_code,
                content_type_code=artifact.content_type_code,
                response_headers_json=capture_result.metadata.get("headers") if isinstance(capture_result.metadata, dict) else None,
                final_url=capture_result.final_url,
            )
            db.add(capture)
            db.flush()
            discovered = self._record_discovered_urls(ctx, capture_id=capture.id, source_url=capture_result.final_url or url, html=capture_result.html or "")
            self_validation_passed = bool(capture_result.raw_bytes)
            ctx.record_trial(
                capture_kind="get",
                capture_id=capture.id,
                success=True,
                self_validation_passed=self_validation_passed,
                validation_report_json={
                    "raw_present": bool(capture_result.raw_bytes),
                    "status_code": capture_result.status_code,
                    "content_type": capture_result.content_type,
                    "discovered_count": len(discovered),
                },
            )
            full_domain = ctx.get_or_create_full_domain(capture_result.final_url or url)
            if full_domain is not None:
                apex_domain = ctx.get_or_create_apex_domain(capture_result.final_url or url)
                if apex_domain is not None:
                    record_domain_success(apex_domain)
            db.commit()
            return {
                "capture_kind": "get",
                "capture_id": capture.id,
                "artifact_id": artifact.id,
                "discovered_count": len(discovered),
            }
        finally:
            db.close()

    def analyze_html(self, workspace_id: int, script_id: int, capture_kind: str, capture_id: int) -> dict:
        _ = workspace_id
        _ = script_id
        return {"capture_kind": capture_kind, "capture_id": capture_id, "status": "stored"}

    def render_view(self, capture_id: int) -> str:
        db = SessionLocal()
        try:
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one_or_none()
            kind = "get"
            if capture is None:
                capture = db.query(PostCapture).filter(PostCapture.id == capture_id).one_or_none()
                kind = "post"
            if capture is None:
                return "<html><body><pre>Capture not found.</pre></body></html>"
            artifact_id = capture.artifact_id if kind == "get" else capture.response_artifact_id
            artifact = db.query(GetArtifact).filter(GetArtifact.id == artifact_id).one_or_none()
            if artifact is None:
                return "<html><body><pre>Artifact not found.</pre></body></html>"
            banner = (
                "<div style='position:sticky;top:0;background:#111;color:#fff;padding:12px;font-family:sans-serif;z-index:9999'>"
                f"script_render[{kind}] — {capture.final_url or ''} — {capture.finished_at.isoformat() if capture.finished_at else ''}"
                + (" — Source: session reuse" if capture.session_credential_id is not None else "")
                + "</div>"
            )
            path = Path(artifact.storage_path)
            if not path.exists():
                return f"<html><body>{banner}<pre>Artifact path not found: {artifact.storage_path}</pre></body></html>"
            raw = path.read_bytes()
            try:
                html = raw.decode("utf-8")
                return f"<html><body>{banner}{html}</body></html>"
            except UnicodeDecodeError:
                return f"<html><body>{banner}<pre>{raw[:4096]!r}</pre></body></html>"
        finally:
            db.close()

    def _record_discovered_urls(self, ctx: ScriptContext, *, capture_id: int, source_url: str, html: str) -> list[dict[str, object]]:
        if not html:
            return []
        tree = HTMLParser(html)
        discovered: list[dict[str, object]] = []
        seen: set[str] = set()
        for selector, attr in (("a[href]", "href"), ("img[src]", "src"), ("script[src]", "src"), ("link[href]", "href"), ("iframe[src]", "src")):
            for node in tree.css(selector):
                value = node.attributes.get(attr)
                if not value:
                    continue
                absolute_url = urljoin(source_url, value)
                if absolute_url in seen:
                    continue
                seen.add(absolute_url)
                discovered.append(
                    {
                        "url": absolute_url,
                        "source_attr": attr,
                        "source_selector": selector,
                        "suggested_priority": self.discovered_priority(attr, absolute_url),
                        "reason": f"discovered_{attr}",
                    }
                )
        for item in discovered[:500]:
            url_row = ctx.get_or_create_url(str(item["url"]), method_name="get")
            ctx.db.add(
                CrawlFrontier(
                    workspace_id=ctx.workspace_id,
                    url_id=url_row.id,
                    source_capture_kind="get",
                    source_capture_id=capture_id,
                    depth=1,
                    suggested_priority=int(item["suggested_priority"]),
                    reason=f"{item['reason']} via {item['source_selector']}",
                    should_render=False,
                    status=FrontierStatus.QUEUED,
                )
            )
        return discovered
