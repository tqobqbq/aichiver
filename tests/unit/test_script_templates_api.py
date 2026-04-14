from webarchiver.api.routes_script_templates import create_script_template


def test_script_template_route_exists() -> None:
    assert callable(create_script_template)
