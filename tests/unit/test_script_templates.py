import ast

from webarchiver.script_templates import render_script_template


def test_render_script_template_contains_class_name() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
    )
    assert 'class MyGeneratedScript' in content
    assert 'generated_records' in content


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
                'requested_capabilities': ['http_get'],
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


def test_render_script_template_exposes_generated_spec_browser_action_plan_metadata() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
        extra_logic={
            'generated_spec_browser_action_plan': [
                {
                    'step': 'open-latest',
                    'capability': 'browser_click',
                    'tool_name': 'browser.click',
                    'action': 'click',
                    'target': "button[data-tab='latest']",
                    'acceptance': 'Latest tab is selected',
                }
            ]
        },
    )

    ast.parse(content)
    assert "generated_spec_browser_action_plan = [{'step': 'open-latest'" in content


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
