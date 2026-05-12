from __future__ import annotations

from webarchiver.scripts_bridge import BaselineCrawlerScript
from webarchiver.capture.requests_capture import fetch_url


class TmpGeneratedExampleScript(BaselineCrawlerScript):
    script_tables = ['tmp_generated_example_records']
    extraction_schema = None

    def capture_transport(self, url: str):
        return fetch_url(url)

    def render_view(self, capture_id: int) -> str:
        html = super().render_view(capture_id)
        banner = "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>TmpGeneratedExampleScript</div>"
        return html.replace('<html><body>', f'<html><body>{banner}', 1) if '<html><body>' in html else html


_SCRIPT = TmpGeneratedExampleScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
