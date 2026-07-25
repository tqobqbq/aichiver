from __future__ import annotations

from scripts.system.script_base import ScriptBase, ScriptRequestSpec
from webarchiver.capture.base import CaptureResult
from webarchiver.script_runtime.request_transport import execute_browser_get


class PlaywrightBaselineScript(ScriptBase):
    script_tables = ["playwright_baseline_records"]
    codec_records = False

    def request_spec(self, url: str, **kwargs: object) -> ScriptRequestSpec:
        request_spec = super().request_spec(url, **kwargs)
        self._validate_request(request_spec)
        return request_spec

    def request_transport(self, request_spec: ScriptRequestSpec) -> CaptureResult:
        self._validate_request(request_spec)
        return execute_browser_get(request_spec.url)

    @staticmethod
    def _validate_request(request_spec: ScriptRequestSpec) -> None:
        if request_spec.method != "get":
            raise ValueError("Playwright baseline transport supports GET only")
        if request_spec.extra:
            raise ValueError(
                "Playwright baseline transport does not support request options"
            )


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
