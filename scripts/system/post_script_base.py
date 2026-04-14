from __future__ import annotations

from pathlib import Path
from urllib.parse import urljoin

import httpx
from selectolax.parser import HTMLParser

from webarchiver.db.enums import CaptureStatus, FrontierStatus, TriggerType
from webarchiver.db.models import CrawlFrontier, GetArtifact, PostCapture
from webarchiver.db.session import SessionLocal
from webarchiver.domain_stats import record_domain_success
from webarchiver.script_context import ScriptContext


class PostBaselineCrawlerScript:
    script_tables = ["post_baseline_records"]

    def simulate_schema(self, workspace_id: int, script_id: int) -> dict:
        _ = workspace_id
        _ = script_id
        return {"mode": "simulate", "tables": self.script_tables, "status": "ok"}

    def apply_schema(self, workspace_id: int, script_id: int) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, workspace_id=workspace_id, script_id=script_id)
            return {
                "mode": "apply",
                "status": "allowed" if ctx.can_enable_real_ddl() else "pending-trials-or-review",
                "tables": self.script_tables,
            }
        finally:
            db.close()

    def build_request(self, url: str, **kwargs) -> tuple[bytes, str]:
        request_body = kwargs.get("request_body") or b""
        request_content_type = kwargs.get("request_content_type") or "application/x-www-form-urlencoded"
        return request_body, request_content_type

    def capture_url(self, workspace_id: int, script_id: int, url: str, **kwargs) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, workspace_id=workspace_id, script_id=script_id)
            request_body, request_content_type = self.build_request(url, **kwargs)
            request_url_row = ctx.get_or_create_url(url, method_name="post")
            with httpx.Client(follow_redirects=True) as client:
                response = client.post(url, content=request_body, headers={"Content-Type": request_content_type})
            response_bytes = response.content
            request_artifact = ctx.store_post_artifact(request_body, request_content_type)
            response_artifact = ctx.store_get_artifact(response_bytes, response.headers.get("content-type"))
            capture = PostCapture(
                workspace_id=workspace_id,
                url_id=request_url_row.id,
                script_id=script_id,
                request_artifact_id=request_artifact.id,
                response_artifact_id=response_artifact.id,
                trigger_type=TriggerType.SEED,
                status=CaptureStatus.COMPLETED,
                http_status=response.status_code,
                content_type_code=response_artifact.content_type_code,
                response_headers_json=dict(response.headers),
                final_url=str(response.url),
            )
            db.add(capture)
            db.flush()
            self._record_discovered_urls(ctx, capture_id=capture.id, source_url=str(response.url), html=response.text if "html" in (response.headers.get("content-type") or "").lower() else "")
            ctx.record_trial(
                capture_kind="post",
                capture_id=capture.id,
                success=True,
                self_validation_passed=True,
                validation_report_json={"status_code": response.status_code, "request_size": len(request_body)},
            )
            apex_domain = ctx.get_or_create_apex_domain(str(response.url))
            if apex_domain is not None:
                record_domain_success(apex_domain)
            db.commit()
            return {
                "capture_kind": "post",
                "capture_id": capture.id,
                "request_artifact_id": request_artifact.id,
                "response_artifact_id": response_artifact.id,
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
            capture = db.query(PostCapture).filter(PostCapture.id == capture_id).one_or_none()
            if capture is None:
                return "<html><body><pre>Capture not found.</pre></body></html>"
            artifact = db.query(GetArtifact).filter(GetArtifact.id == capture.response_artifact_id).one_or_none()
            if artifact is None:
                return "<html><body><pre>Response artifact not found.</pre></body></html>"
            banner = (
                "<div style='position:sticky;top:0;background:#111;color:#fff;padding:12px;font-family:sans-serif;z-index:9999'>"
                f"script_render[post] — {capture.final_url or ''} — {capture.finished_at.isoformat() if capture.finished_at else ''}"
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

    def _record_discovered_urls(self, ctx: ScriptContext, *, capture_id: int, source_url: str, html: str) -> None:
        if not html:
            return
        tree = HTMLParser(html)
        discovered: set[tuple[str, str]] = set()
        for selector, attr in (("a[href]", "href"), ("img[src]", "src"), ("script[src]", "src"), ("link[href]", "href"), ("iframe[src]", "src")):
            for node in tree.css(selector):
                value = node.attributes.get(attr)
                if not value:
                    continue
                discovered.add((value, attr))
        for value, attr in list(discovered)[:500]:
            absolute_url = urljoin(source_url, value)
            url_row = ctx.get_or_create_url(absolute_url, method_name="get")
            ctx.db.add(
                CrawlFrontier(
                    workspace_id=ctx.workspace_id,
                    url_id=url_row.id,
                    source_capture_kind="post",
                    source_capture_id=capture_id,
                    depth=1,
                    suggested_priority=40,
                    reason=f"discovered_{attr}",
                    should_render=False,
                    status=FrontierStatus.QUEUED,
                )
            )
