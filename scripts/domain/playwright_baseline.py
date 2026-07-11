from __future__ import annotations

from webarchiver.capture.playwright_capture import capture_with_playwright
from scripts.system.baseline_script_base import BaselineCrawlerScript


class PlaywrightBaselineScript(BaselineCrawlerScript):
    script_tables = ["playwright_baseline_records"]

    def capture_transport(self, url: str):
        return capture_with_playwright(url)


_SCRIPT = PlaywrightBaselineScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
render_capture = _SCRIPT.render_capture
