from webarchiver.script_templates import render_script_template


def test_render_script_template_contains_class_name() -> None:
    content = render_script_template(
        class_name='MyGeneratedScript',
        module_capture_transport='webarchiver.capture.requests_capture.fetch_url',
        script_tables=['generated_records'],
    )
    assert 'class MyGeneratedScript' in content
    assert 'generated_records' in content
