from webarchiver.routes.exporter import render_router_source


def test_render_router_source_includes_domain_map() -> None:
    source = render_router_source({"example.com": "domain/example_com.py"})
    assert "DOMAIN_SCRIPT_MAP" in source
    assert "'example.com': 'domain/example_com.py'" in source


def test_render_router_source_orders_domains_deterministically() -> None:
    source = render_router_source({"z.com": "domain/z.py", "a.com": "domain/a.py"})
    first_index = source.index("'a.com'")
    second_index = source.index("'z.com'")
    assert first_index < second_index
