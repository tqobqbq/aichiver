from __future__ import annotations

from pathlib import Path as _Path

from scripts.system.site_script_base import SiteScript


class TestSiteScript(SiteScript):
    package_dir = str(_Path(__file__).resolve().parent)
    script_provenance_path = str(_Path(__file__).resolve())

    def capture_transport(self, url):
        raise NotImplementedError


_SCRIPT = TestSiteScript()
render_url = _SCRIPT.render_url
get_record_by_url = _SCRIPT.get_record_by_url
