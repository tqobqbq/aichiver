from webarchiver.api.routes_tables import list_table_rows, list_tables


def test_table_routes_exist() -> None:
    assert callable(list_tables)
    assert callable(list_table_rows)


def test_list_tables_exposes_allowlisted_operational_tables() -> None:
    result = list_tables()

    table_names = {row["name"] for row in result["items"]}
    assert {"captures", "frontier_urls"}.issubset(table_names)
    assert "proxies" not in table_names
    assert "search_documents" not in table_names
