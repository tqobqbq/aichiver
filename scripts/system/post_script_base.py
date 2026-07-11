from __future__ import annotations

"""Raw POST preset built on the unified script base."""

from scripts.system.script_base import ScriptBase


class PostBaselineCrawlerScript(ScriptBase):
    """Keep complete POST responses instead of codec-derived records."""

    save_useful_information_only = False


_SCRIPT = PostBaselineCrawlerScript()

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
