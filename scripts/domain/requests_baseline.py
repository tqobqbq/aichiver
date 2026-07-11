from __future__ import annotations

from webarchiver.capture.requests_capture import fetch_url
from scripts.system.script_base import ScriptBase


class RequestsBaselineScript(ScriptBase):
    script_tables = ["requests_baseline_records"]
    save_useful_information_only = False

    def capture_transport(self, url: str):
        return fetch_url(url)


_SCRIPT = RequestsBaselineScript()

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
