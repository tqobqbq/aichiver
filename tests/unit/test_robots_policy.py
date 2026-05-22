from webarchiver.scheduler.robots import evaluate_robots_policy


def test_evaluate_robots_policy_uses_body_without_network_read() -> None:
    result = evaluate_robots_policy(
        "https://example.com/private/page",
        """
        User-agent: *
        Disallow: /private
        Allow: /private/public
        """,
        user_agent="WebArchiverBot",
    )

    assert result.allowed is False
    assert result.robots_url == "https://example.com/robots.txt"
    assert result.target_url == "https://example.com/private/page"
    assert result.user_agent == "WebArchiverBot"
    assert result.source == "robots_body"


def test_evaluate_robots_policy_extracts_crawl_delay_and_request_rate() -> None:
    result = evaluate_robots_policy(
        "https://example.com/public/page",
        """
        User-agent: WebArchiverBot
        Allow: /
        Crawl-delay: 7
        Request-rate: 3/20
        """,
        user_agent="WebArchiverBot",
    )

    assert result.allowed is True
    assert result.crawl_delay_seconds == 7
    assert result.request_rate == {"requests": 3, "seconds": 20}


def test_robots_policy_result_serializes_to_evidence_json() -> None:
    result = evaluate_robots_policy(
        "https://example.com/public/page",
        """
        User-agent: WebArchiverBot
        Allow: /
        Crawl-delay: 7
        Request-rate: 3/20
        """,
        user_agent="WebArchiverBot",
    )

    assert result.to_evidence_json() == {
        "target_url": "https://example.com/public/page",
        "robots_url": "https://example.com/robots.txt",
        "user_agent": "WebArchiverBot",
        "allowed": True,
        "crawl_delay_seconds": 7,
        "request_rate": {"requests": 3, "seconds": 20},
        "source": "robots_body",
    }
