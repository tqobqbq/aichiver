from webarchiver.script_loader import _load_router_module


def test_route_url_returns_example_script_for_example_domain() -> None:
    router = _load_router_module()
    path = router.route_url('https://example.com/')
    assert path is not None
    assert path.endswith('example_com.py')
