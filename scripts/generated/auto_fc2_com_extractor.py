from __future__ import annotations

from webarchiver.scripts_bridge import BaselineCrawlerScript
from webarchiver.capture.requests_capture import fetch_url


class AutoFc2ComExtractorScript(BaselineCrawlerScript):
    script_tables = ['stories']
    extraction_schema = {'record_type': 'fiction_story', 'fields': [{'name': 'title', 'field_type': 'string', 'required': True, 'description': 'Japanese story title from daimei a text, e.g. 古びた温室.', 'confidence_threshold': None, 'provenance_selector': None}, {'name': 'story_url', 'field_type': 'url', 'required': True, 'description': 'Absolute same-site URL for the linked fiction/story detail page under /f/ or /f/o/.', 'confidence_threshold': None, 'provenance_selector': None}, {'name': 'description', 'field_type': 'text', 'required': False, 'description': 'Story description/cast/theme text from the sibling setumei tag.', 'confidence_threshold': None, 'provenance_selector': None}, {'name': 'source_url', 'field_type': 'url', 'required': True, 'description': 'URL of the menu/list page where the record was found.', 'confidence_threshold': None, 'provenance_selector': None}, {'name': 'link_path', 'field_type': 'string', 'required': False, 'description': 'Original relative href value from the menu entry.', 'confidence_threshold': None, 'provenance_selector': None}], 'key_fields': ['story_url'], 'page_type': None}
    capability_policy = {'policy_version': '2026-05-12.1', 'status': 'allowed', 'requested_capabilities': ['http_get', 'html_parse', 'link_discovery', 'schema_declaration', 'render_view', 'structured_extraction'], 'allowed_capabilities': ['http_get', 'html_parse', 'link_discovery', 'render_view', 'schema_declaration', 'structured_extraction'], 'blocked_capabilities': [], 'required_transport_capabilities': ['http_get'], 'missing_transport_capabilities': [], 'checks': {'transport_allowed': True, 'requested_capabilities_supported': True, 'transport_capabilities_declared': True, 'script_name_safe': True, 'script_tables_safe': True}, 'failures': [], 'runtime_policy_version': '2026-05-16.1', 'runtime_capabilities': ['requests_fetch', 'extract_structured', 'collect_links', 'browser_navigate'], 'non_runtime_capabilities': ['schema_declaration'], 'runtime_capability_mapping': [{'generated_capability': 'http_get', 'runtime_capability': 'requests_fetch'}, {'generated_capability': 'html_parse', 'runtime_capability': 'extract_structured'}, {'generated_capability': 'link_discovery', 'runtime_capability': 'collect_links'}, {'generated_capability': 'schema_declaration', 'runtime_capability': None}, {'generated_capability': 'render_view', 'runtime_capability': 'browser_navigate'}, {'generated_capability': 'structured_extraction', 'runtime_capability': 'extract_structured'}], 'runtime_capability_decision': {'policy_version': '2026-05-16.1', 'decision': 'block', 'allowed': False, 'runtime_mode': 'requests_only', 'recommended_mode': 'selective_render', 'requested_capabilities': ['requests_fetch', 'extract_structured', 'collect_links', 'browser_navigate'], 'allowed_capabilities': ['collect_links', 'emit_capture', 'emit_discovered_url', 'extract_structured', 'proxy_fetch', 'requests_fetch'], 'blocked_capabilities': ['browser_navigate'], 'reasons': ['browser capability browser_navigate requires selective_render or browser_first']}}
    generated_spec_save_policy = None
    generated_spec_browser_action_plan = None
    generated_spec_field_quality_expectations = None

    def capture_transport(self, url: str):
        return fetch_url(url)

    def render_view(self, capture_id: int) -> str:
        html = super().render_view(capture_id)
        banner = "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>FC2 fiction menu story index</div>"
        return html.replace('<html><body>', f'<html><body>{banner}', 1) if '<html><body>' in html else html


_SCRIPT = AutoFc2ComExtractorScript()

simulate_schema = _SCRIPT.simulate_schema
apply_schema = _SCRIPT.apply_schema
capture_url = _SCRIPT.capture_url
analyze_html = _SCRIPT.analyze_html
render_view = _SCRIPT.render_view
