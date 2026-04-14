from webarchiver.db.enums import PageType
from webarchiver.parsing.page_classifier import classify_page


def test_classify_home_page() -> None:
    assert classify_page("https://example.com/") == PageType.HOME


def test_classify_thread_page() -> None:
    assert classify_page("https://forum.example.com/thread/123") == PageType.THREAD


def test_classify_search_page() -> None:
    assert classify_page("https://example.com/search?q=claude") == PageType.SEARCH
