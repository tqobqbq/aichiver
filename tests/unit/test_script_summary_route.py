from webarchiver.api.routes_scripts import script_summary


def test_script_summary_route_exists() -> None:
    assert callable(script_summary)
