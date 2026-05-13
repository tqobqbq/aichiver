from webarchiver.parsing.links import ExtractedLink
from webarchiver.scheduler.orchestrator import CrawlOrchestrator


def test_crawl_once_returns_extracted_link_objects(monkeypatch) -> None:
    class DummyCapture:
        final_url = "https://example.com/final"
        html = '<main><p><a href="/topic">Topic link</a></p></main>'

    monkeypatch.setattr("webarchiver.scheduler.orchestrator.fetch_url", lambda url: DummyCapture())
    monkeypatch.setattr("webarchiver.scheduler.orchestrator.extract_title", lambda html: "Example")
    monkeypatch.setattr("webarchiver.scheduler.orchestrator.classify_page", lambda url, title: "article")
    monkeypatch.setattr("webarchiver.scheduler.orchestrator.extract_comments", lambda html: [])
    monkeypatch.setattr("webarchiver.scheduler.orchestrator.extract_main_text", lambda html: "Body")

    result = CrawlOrchestrator().crawl_once("https://example.com/start")

    assert result["links"]
    assert isinstance(result["links"][0], ExtractedLink)
