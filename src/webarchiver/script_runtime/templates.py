from __future__ import annotations

from html import escape
from pathlib import Path


def render_script_template(class_name: str, module_capture_transport: str, script_tables: list[str], extra_logic: dict | None = None) -> str:
    extra_logic = extra_logic or {}
    table_literal = repr(script_tables)
    extraction_schema = extra_logic.get('extraction_schema')
    extraction_schema_literal = repr(extraction_schema) if isinstance(extraction_schema, dict) else 'None'
    capability_policy = extra_logic.get('capability_policy')
    capability_policy_literal = repr(capability_policy) if isinstance(capability_policy, dict) else 'None'
    generated_spec_save_policy = extra_logic.get('generated_spec_save_policy')
    generated_spec_save_policy_literal = repr(generated_spec_save_policy) if isinstance(generated_spec_save_policy, dict) else 'None'
    generated_spec_browser_action_plan = extra_logic.get('generated_spec_browser_action_plan')
    generated_spec_browser_action_plan_literal = (
        repr(generated_spec_browser_action_plan) if isinstance(generated_spec_browser_action_plan, list) else 'None'
    )
    generated_spec_field_quality_expectations = extra_logic.get('generated_spec_field_quality_expectations')
    generated_spec_field_quality_expectations_literal = (
        repr(generated_spec_field_quality_expectations)
        if isinstance(generated_spec_field_quality_expectations, list)
        else 'None'
    )
    save_useful_information_only = bool(extra_logic.get('save_useful_information_only', True))
    thread_bias = bool(extra_logic.get('thread_bias'))
    article_bias = bool(extra_logic.get('article_bias'))
    tag_bias = bool(extra_logic.get('tag_bias'))
    archive_bias = bool(extra_logic.get('archive_bias'))
    render_label = str(extra_logic.get('render_label') or class_name)
    banner_html = (
        "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>"
        f"{escape(render_label, quote=True)}</div>"
    )
    banner_literal = repr(banner_html)
    extra_methods = []
    if thread_bias or article_bias or tag_bias or archive_bias:
        extra_methods.append(f'''
    def discovered_priority(self, attr: str, absolute_url: str) -> int:
        score = super().discovered_priority(attr, absolute_url)
        if {thread_bias!r} and ('/thread/' in absolute_url or '/topic/' in absolute_url):
            score += 20
        if {article_bias!r} and ('/post/' in absolute_url or '/article/' in absolute_url):
            score += 15
        if {tag_bias!r} and '/tag/' in absolute_url:
            score += 10
        if {archive_bias!r} and '/archive/' in absolute_url:
            score += 8
        return score
''')
    extra_methods.append(f'''
    def render_view(self, capture_id: int) -> str:
        html = super().render_view(capture_id)
        banner = {banner_literal}
        return html.replace('<html><body>', f'<html><body>{{banner}}', 1) if '<html><body>' in html else html
''')
    methods_block = "\n".join(extra_methods)
    return f'''from __future__ import annotations\n\nfrom pathlib import Path as _Path\n\nfrom scripts.system.script_base import ScriptBase\nfrom {module_capture_transport.rsplit('.', 1)[0]} import {module_capture_transport.rsplit('.', 1)[1]}\n\n\nclass {class_name}(ScriptBase):\n    package_dir = str(_Path(__file__).resolve().parent)\n    script_provenance_path = str(_Path(__file__).resolve())\n    script_tables = {table_literal}\n    extraction_schema = {extraction_schema_literal}\n    capability_policy = {capability_policy_literal}\n    generated_spec_save_policy = {generated_spec_save_policy_literal}\n    generated_spec_browser_action_plan = {generated_spec_browser_action_plan_literal}\n    generated_spec_field_quality_expectations = {generated_spec_field_quality_expectations_literal}\n    save_useful_information_only = {save_useful_information_only!r}\n\n    def capture_transport(self, url: str):\n        return {module_capture_transport.rsplit('.', 1)[1]}(url)\n{methods_block}\n\n_SCRIPT = {class_name}()\n\nrun = _SCRIPT.run\nsimulate_schema = _SCRIPT.simulate_schema\napply_schema = _SCRIPT.apply_schema\ncapture_url = _SCRIPT.capture_url\nanalyze_html = _SCRIPT.analyze_html\nrender_view = _SCRIPT.render_view\nrender_capture = _SCRIPT.render_capture\nrender = _SCRIPT.render\nrender_url = _SCRIPT.render_url\nget_record_by_url = _SCRIPT.get_record_by_url\ndiscover_urls = _SCRIPT.discover_urls\nreceive_url = _SCRIPT.receive_url\n'''


def write_script_template(file_path: str, class_name: str, module_capture_transport: str, script_tables: list[str], extra_logic: dict | None = None) -> str:
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = render_script_template(
        class_name=class_name,
        module_capture_transport=module_capture_transport,
        script_tables=script_tables,
        extra_logic=extra_logic or {},
    )
    path.write_text(content, encoding="utf-8")
    return str(path)
