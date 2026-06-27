from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

import httpx
from selectolax.parser import HTMLParser

from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.enums import CaptureStatus, TriggerType
from webarchiver.db.models import Artifact, PostCapture
from webarchiver.db.session import SessionLocal
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.storage.factory import build_artifact_storage


class PostBaselineCrawlerScript:
    script_tables = ["post_baseline_records"]

    def simulate_schema(self, script_id: int) -> dict:
        _ = script_id
        return {"mode": "simulate", "tables": self.script_tables, "status": "ok"}

    def apply_schema(self, script_id: int) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, script_id=script_id)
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

    def capture_url(self, script_id: int, url: str, **kwargs) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, script_id=script_id)
            request_body, request_content_type = self.build_request(url, **kwargs)
            request_url_row = ctx.get_or_create_url(url, method_name="post")
            with httpx.Client(follow_redirects=True) as client:
                response = client.post(url, content=request_body, headers={"Content-Type": request_content_type})
            response_bytes = response.content
            request_artifact = ctx.store_artifact(request_body, request_content_type)
            response_artifact = ctx.store_artifact(response_bytes, response.headers.get("content-type"))
            captured_at = datetime.now(UTC)
            capture = PostCapture(
                url_id=request_url_row.id,
                script_id=script_id,
                request_artifact_id=request_artifact.id,
                response_artifact_id=response_artifact.id,
                artifact_processor_script_id=0,
                trigger_type=TriggerType.SEED,
                status=CaptureStatus.COMPLETED,
                http_status=response.status_code,
                request_content_type_code=content_type_codes.get_or_create(db, request_content_type),
                content_type_code=content_type_codes.get_or_create(db, response.headers.get("content-type") or "application/octet-stream"),
                final_url=str(response.url),
                started_at=captured_at,
                finished_at=captured_at,
            )
            db.add(capture)
            db.flush()
            self._record_discovered_urls(
                ctx,
                capture_id=capture.id,
                source_url=str(response.url),
                html=response.text if "html" in (response.headers.get("content-type") or "").lower() else "",
            )
            ctx.record_trial(
                capture_kind="post",
                capture_id=capture.id,
                success=True,
                self_validation_passed=True,
                validation_report_json={"status_code": response.status_code, "request_size": len(request_body)},
            )
            apex_domain = ctx.get_or_create_apex_domain(str(response.url))
            if apex_domain is not None:
                apex_domain.crawl_count = (apex_domain.crawl_count or 0) + 1
                apex_domain.success_count = (apex_domain.success_count or 0) + 1
            db.commit()
            return {
                "capture_kind": "post",
                "capture_id": capture.id,
                "request_artifact_id": request_artifact.id,
                "response_artifact_id": response_artifact.id,
            }
        finally:
            db.close()

    def analyze_html(self, script_id: int, capture_kind: str, capture_id: int) -> dict:
        _ = script_id
        return {"capture_kind": capture_kind, "capture_id": capture_id, "status": "stored"}

    def render_view(self, capture_id: int) -> str:
        db = SessionLocal()
        try:
            capture = db.query(PostCapture).filter(PostCapture.id == capture_id).one_or_none()
            if capture is None:
                return "<html><body><pre>Capture not found.</pre></body></html>"
            artifact = db.query(Artifact).filter(Artifact.id == capture.response_artifact_id).one_or_none()
            if artifact is None:
                return "<html><body><pre>Response artifact not found.</pre></body></html>"
            banner = (
                "<div style='position:sticky;top:0;background:#111;color:#fff;padding:12px;font-family:sans-serif;z-index:9999'>"
                f"script_render[post] — {capture.final_url or ''} — {capture.finished_at.isoformat() if capture.finished_at else ''}"
                + (" — Source: session reuse" if capture.session_credential_id is not None else "")
                + "</div>"
            )
            try:
                raw = build_artifact_storage().get_bytes(artifact.storage_path)
            except FileNotFoundError:
                return f"<html><body>{banner}<pre>Artifact path not found: {artifact.storage_path}</pre></body></html>"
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
        for value, _attr in list(discovered)[:500]:
            absolute_url = urljoin(source_url, value)
            absolute_parts = urlsplit(absolute_url)
            if absolute_parts.scheme not in {"http", "https"} or absolute_parts.fragment:
                continue
            ctx.ingest_discovered_url(absolute_url, method_name="get")


_SCRIPT = PostBaselineCrawlerScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
