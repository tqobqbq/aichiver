from __future__ import annotations

from scripts.system.post_script_base import PostBaselineCrawlerScript


class PostBaselineScript(PostBaselineCrawlerScript):
    script_tables = ["post_baseline_records"]


_SCRIPT = PostBaselineScript()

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
