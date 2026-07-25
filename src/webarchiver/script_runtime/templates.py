from __future__ import annotations

from html import escape
from pathlib import Path


_URL_PATH_BIAS_HINTS = frozenset({"thread_bias", "article_bias", "tag_bias", "archive_bias"})
_TEMPLATE_METADATA_FIELDS = (
    ("extraction_schema", dict),
    ("capability_policy", dict),
    ("generated_spec_save_policy", dict),
    ("generated_spec_browser_action_plan", list),
    ("generated_spec_field_quality_expectations", list),
)


def validate_script_template_logic(extra_logic: dict | None) -> None:
    forbidden_hints = sorted(_URL_PATH_BIAS_HINTS.intersection(extra_logic or {}))
    if forbidden_hints:
        raise ValueError(
            "URL path bias template hints are not supported: " + ", ".join(forbidden_hints)
        )


def _render_metadata(extra_logic: dict) -> str:
    lines: list[str] = []
    for name, kind in _TEMPLATE_METADATA_FIELDS:
        value = extra_logic.get(name)
        literal = repr(value) if isinstance(value, kind) else "None"
        lines.append(f"    {name} = {literal}")
    return "\n".join(lines)


def render_script_template(
    class_name: str,
    script_tables: list[str],
    extra_logic: dict | None = None,
) -> str:
    extra_logic = extra_logic or {}
    validate_script_template_logic(extra_logic)
    metadata_block = _render_metadata(extra_logic)
    codec_records = bool(extra_logic.get("codec_records", True))
    render_label = str(extra_logic.get("render_label") or class_name)
    banner_html = (
        "<div style='background:#14324a;color:#fff;padding:8px;font-family:sans-serif'>"
        f"{escape(render_label, quote=True)}</div>"
    )
    methods_block = f'''
    def render_view(self, capture_id: int) -> str:
        html = super().render_view(capture_id)
        banner = {banner_html!r}
        if '<html><body>' not in html:
            return html
        return html.replace('<html><body>', f'<html><body>{{banner}}', 1)
'''
    return f'''from __future__ import annotations

from pathlib import Path as _Path

from scripts.system.script_base import ScriptBase


class {class_name}(ScriptBase):
    package_dir = str(_Path(__file__).resolve().parent)
    script_provenance_path = str(_Path(__file__).resolve())
    script_tables = {script_tables!r}
{metadata_block}
    codec_records = {codec_records!r}
{methods_block}

_SCRIPT = {class_name}()

run = _SCRIPT.run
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
'''


def write_script_template(
    file_path: str,
    class_name: str,
    script_tables: list[str],
    extra_logic: dict | None = None,
) -> str:
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = render_script_template(
        class_name=class_name,
        script_tables=script_tables,
        extra_logic=extra_logic or {},
    )
    path.write_text(content, encoding="utf-8")
    return str(path)
