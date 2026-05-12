from __future__ import annotations

from webarchiver.scripts_bridge import BaselineCrawlerScript
from webarchiver.capture.requests_capture import fetch_url


class TmpGeneratedLogicScript(BaselineCrawlerScript):
    script_tables = ['tmp_generated_logic_records']
    extraction_schema = None

    def capture_transport(self, url: str):
        return fetch_url(url)

    def discovered_priority(self, attr: str, absolute_url: str) -> int:
        score = super().discovered_priority(attr, absolute_url)
        if True and ('/thread/' in absolute_url or '/topic/' in absolute_url):
            score += 20
        if True and ('/post/' in absolute_url or '/article/' in absolute_url):
            score += 15
        if False and '/tag/' in absolute_url:
            score += 10
        if False and '/archive/' in absolute_url:
            score += 8
        return score


    def render_view(self, capture_id: int) -> str:
        html = super().render_view(capture_id)
        banner = "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>TmpGeneratedLogicScript</div>"
        return html.replace('<html><body>', f'<html><body>{banner}', 1) if '<html><body>' in html else html


_SCRIPT = TmpGeneratedLogicScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
