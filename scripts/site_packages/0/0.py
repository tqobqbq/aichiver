from __future__ import annotations

from pathlib import Path as _Path

from scripts.system.site_script_base import SiteScript


class DefaultRouteScript(SiteScript):
    package_dir = str(_Path(__file__).resolve().parent)
    script_provenance_path = str(_Path(__file__).resolve())
    script_tables = ["default_route_records"]
    save_useful_information_only = False


_SCRIPT = DefaultRouteScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
render_capture = _SCRIPT.render_capture
render = _SCRIPT.render
render_url = _SCRIPT.render_url
get_record_by_url = _SCRIPT.get_record_by_url
discover_urls = _SCRIPT.discover_urls
receive_url = _SCRIPT.receive_url
