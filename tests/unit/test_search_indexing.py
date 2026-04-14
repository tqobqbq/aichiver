from webarchiver.search.indexing import build_search_document


def test_build_search_document_joins_non_empty_parts() -> None:
    value = build_search_document("Title", None, "Body text")
    assert value == "Title\nBody text"
