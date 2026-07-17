import ast

from webarchiver.script_runtime.templates import render_script_template


def test_render_script_template_contains_class_name() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
    )
    assert 'from scripts.system.script_base import ScriptBase' in content
    assert 'class MyGeneratedScript(ScriptBase)' in content
    assert 'generated_records' in content
    assert 'codec_records = True' in content
    assert 'package_dir = str(_Path(__file__).resolve().parent)' in content
    assert 'render_capture = _SCRIPT.render_capture' in content
    assert 'run = _SCRIPT.run' in content
    assert 'render_record' not in content


def test_render_script_template_exposes_extraction_schema_metadata() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
        extra_logic={
            'extraction_schema': {
                'record_type': 'article',
                'fields': [
                    {'name': 'title', 'field_type': 'string', 'required': True, 'description': None},
                ],
                'key_fields': ['title'],
            }
        },
    )

    ast.parse(content)
    assert "extraction_schema = {'record_type': 'article'" in content


def test_render_script_template_exposes_capability_policy_metadata() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
        extra_logic={
            'capability_policy': {
                'policy_version': '2026-05-12.1',
                'status': 'allowed',
                'requested_capabilities': ['requests_fetch'],
            }
        },
    )

    ast.parse(content)
    assert "capability_policy = {'policy_version': '2026-05-12.1'" in content


def test_render_script_template_exposes_generated_spec_save_policy_metadata() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
        extra_logic={
            'generated_spec_save_policy': {
                'useful_information': ['article body', 'published date'],
                'template_noise': ['site nav', 'footer links'],
                'evidence_requirements': ['raw capture id'],
                'raw_capture_policy': 'required',
            }
        },
    )

    ast.parse(content)
    assert "generated_spec_save_policy = {'useful_information': ['article body', 'published date']" in content


def test_render_script_template_exposes_generated_spec_field_quality_expectations_metadata() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
        extra_logic={
            'generated_spec_field_quality_expectations': [
                {
                    'field': 'title',
                    'quality_expectations': ['non-empty after trimming'],
                    'evidence_selectors': ['h1'],
                    'evidence_required': True,
                }
            ]
        },
    )

    ast.parse(content)
    assert "generated_spec_field_quality_expectations = [{'field': 'title'" in content


def test_render_script_template_escapes_render_label_as_source_and_html_literal() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
        extra_logic={'render_label': 'generated:"bad"<script>alert(1)</script>'},
    )

    ast.parse(content)
    assert 'generated:&quot;bad&quot;&lt;script&gt;alert(1)&lt;/script&gt;' in content
    assert 'generated:"bad"<script>alert(1)</script>' not in content


def test_render_script_template_uses_live_candidate_evaluation_hook_for_biases() -> None:
    content = render_script_template(
        class_name="MyGeneratedScript",
        module_capture_transport="webarchiver.capture.requests_capture.fetch_url",
        script_tables=["generated_records"],
        extra_logic={"thread_bias": True},
    )

    ast.parse(content)
    assert "def evaluate_url_candidate(self, candidate, context):" in content
    assert "super().evaluate_url_candidate(candidate, context)" in content
    assert "discovered_priority" not in content
