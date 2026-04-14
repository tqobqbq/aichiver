from __future__ import annotations

from scripts.system.baseline_script_base import BaselineCrawlerScript
from webarchiver.capture.requests_capture import fetch_url


class TmpGeneratedSecondScript(BaselineCrawlerScript):
    script_tables = ['tmp_generated_second_records']

    def capture_transport(self, url: str):
        return fetch_url(url)


_SCRIPT = TmpGeneratedSecondScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
