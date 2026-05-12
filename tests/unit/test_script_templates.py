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
