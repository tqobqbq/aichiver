from webarchiver.db.enums import LinkDecision
from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.link_scorer import score_link


def test_score_content_link_as_crawl() -> None:
    features = compute_features("https://example.com/", "https://example.com/post/hello-world")
    score, decision, _breakdown = score_link(features)
    assert score >= 50
    assert decision == LinkDecision.CRAWL


def test_score_search_trap_as_skip() -> None:
    features = compute_features("https://example.com/", "https://example.com/search?q=test")
    _score, decision, _breakdown = score_link(features)
    assert decision == LinkDecision.SKIP
