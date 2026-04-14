from webarchiver.api.routes_captures import render_capture


def test_render_route_exists() -> None:
    assert callable(render_capture)
