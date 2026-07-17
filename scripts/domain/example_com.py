from __future__ import annotations

from selectolax.parser import HTMLParser

from webarchiver.capture.requests_capture import fetch_url
from scripts.system.script_base import ScriptBase


class ExampleComScript(ScriptBase):
    script_tables = ["example_com_records"]
    codec_records = False

    def capture_transport(self, url: str):
        return fetch_url(url)

    def evaluate_url_candidate(self, candidate, context):
        candidate = super().evaluate_url_candidate(candidate, context)
        if candidate.rejected:
            return candidate
        adjustment = 0
        if '/thread/' in candidate.url or '/topic/' in candidate.url:
            adjustment += 25
        if '/post/' in candidate.url or '/article/' in candidate.url:
            adjustment += 20
        if '/tag/' in candidate.url or '/archive/' in candidate.url:
            adjustment += 10
        if '/feed' in candidate.url or '/rss' in candidate.url:
            adjustment += 5
        if adjustment:
            candidate.score.rule_score = min(100, candidate.score.rule_score + adjustment)
            candidate.score.priority_score = min(100, candidate.score.priority_score + adjustment)
            candidate.score.breakdown["script_adjustment"] = adjustment
        return candidate

    def analyze_html(self, script_id: int, capture_kind: str, capture_id: int) -> dict:
        from webarchiver.db.models import GetCapture, Artifact
        from webarchiver.db.session import SessionLocal

        db = SessionLocal()
        try:
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one_or_none()
            if capture is None or capture.artifact_id is None:
                return {"capture_kind": capture_kind, "capture_id": capture_id, "status": "missing-capture"}
            artifact = db.query(Artifact).filter(Artifact.id == capture.artifact_id).one_or_none()
            if artifact is None:
                return {"capture_kind": capture_kind, "capture_id": capture_id, "status": "missing-artifact"}
            raw = open(artifact.storage_path, 'rb').read() if artifact.storage_path else b''
            try:
                html = raw.decode('utf-8')
            except UnicodeDecodeError:
                html = ''
            tree = HTMLParser(html) if html else None
            title = tree.css_first('title').text(strip=True) if tree and tree.css_first('title') else None
            body_len = len(tree.body.text(strip=True)) if tree and tree.body else 0
            page_hint = 'listing'
            priority = 40
            render_hint = 'prefer_raw_html'
            if capture.final_url and ('/post/' in capture.final_url or '/thread/' in capture.final_url or '/article/' in capture.final_url):
                page_hint = 'detail'
                priority = 85
                render_hint = 'detail_focus'
            elif capture.final_url and ('/tag/' in capture.final_url or '/archive/' in capture.final_url):
                page_hint = 'index'
                priority = 55
                render_hint = 'index_focus'
            return {
                'capture_kind': capture_kind,
                'capture_id': capture_id,
                'status': 'stored',
                'title': title,
                'page_hint': page_hint,
                'body_length': body_len,
                'suggested_priority': priority,
                'render_hint': render_hint,
            }
        finally:
            db.close()

    def render_view(self, capture_id: int) -> str:
        html = super().render_view(capture_id)
        banner = "<div style='background:#0b2239;color:#fff;padding:8px;font-family:sans-serif'>example.com specialized render · raw-html-preferred</div>"
        return html.replace('<html><body>', f'<html><body>{banner}', 1) if '<html><body>' in html else html


_SCRIPT = ExampleComScript()

run = _SCRIPT.run
simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
render_capture = _SCRIPT.render_capture
render = _SCRIPT.render
render_url = _SCRIPT.render_url
receive_url = _SCRIPT.receive_url
