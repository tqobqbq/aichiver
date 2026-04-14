from webarchiver.api.routes_generated_scripts import list_generated_scripts, preview_generated_script


def test_generated_script_preview_routes_exist() -> None:
    assert callable(list_generated_scripts)
    assert callable(preview_generated_script)
