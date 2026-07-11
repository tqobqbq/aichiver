from __future__ import annotations

from webarchiver.capture.requests_capture import fetch_url
from scripts.system.baseline_script_base import BaselineCrawlerScript


class RequestsBaselineScript(BaselineCrawlerScript):
    script_tables = ["requests_baseline_records"]

    def capture_transport(self, url: str):
        return fetch_url(url)


_SCRIPT = RequestsBaselineScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
render_capture = _SCRIPT.render_capture
render = _SCRIPT.render
