from webarchiver.api.routes_generated_scripts import diff_generated_scripts


def test_generated_diff_route_exists() -> None:
    assert callable(diff_generated_scripts)
