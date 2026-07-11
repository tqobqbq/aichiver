from __future__ import annotations

from webarchiver.capture.playwright_capture import capture_with_playwright
from scripts.system.script_base import ScriptBase


class PlaywrightBaselineScript(ScriptBase):
    script_tables = ["playwright_baseline_records"]
    save_useful_information_only = False

    def capture_transport(self, url: str):
        return capture_with_playwright(url)


_SCRIPT = PlaywrightBaselineScript()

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
