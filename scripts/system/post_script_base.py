from __future__ import annotations

"""Compatibility entrypoints for the legacy POST baseline module.

POST and GET now share the single :class:`SiteScript` implementation and its
provider, persistence, and rendering pipeline.
"""

from scripts.system.site_script_base import SiteScript


class PostBaselineCrawlerScript(SiteScript):
    """Legacy raw POST baseline using the unified SiteScript request pipeline."""

    save_useful_information_only = False


_SCRIPT = PostBaselineCrawlerScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
render_capture = _SCRIPT.render_capture
