from urllib.error import HTTPError

from webarchiver.scheduler.robots import evaluate_robots_policy, fetch_robots_txt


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


class _FakeResponse:
    status = 200

    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self, _size: int) -> bytes:
        return self._body


class _FakeOpener:
    def __init__(self, response: object) -> None:
        self.response = response
        self.requests: list[object] = []

    def open(self, request: object, *, timeout: float) -> object:
        self.requests.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_fetch_robots_txt_returns_body_without_using_global_network() -> None:
    opener = _FakeOpener(_FakeResponse(b"User-agent: *\nDisallow: /private\n"))

    result = fetch_robots_txt("https://example.com/private/page", opener=opener, timeout_seconds=2.5)

    assert result.status == "fetched"
    assert result.status_code == 200
    assert result.body == "User-agent: *\nDisallow: /private\n"
    assert result.robots_url == "https://example.com/robots.txt"
    request, timeout = opener.requests[0]
    assert request.full_url == "https://example.com/robots.txt"
    assert request.headers["User-agent"] == "WebArchiverBot"
    assert timeout == 2.5


def test_fetch_robots_txt_treats_404_as_not_found() -> None:
    opener = _FakeOpener(
        HTTPError(
            "https://example.com/robots.txt",
            404,
            "Not Found",
            hdrs=None,
            fp=None,
        )
    )

    result = fetch_robots_txt("https://example.com/page", opener=opener)

    assert result.status == "not_found"
    assert result.status_code == 404
    assert result.body is None


def test_fetch_robots_txt_returns_compact_error_for_network_failure() -> None:
    opener = _FakeOpener(TimeoutError("timed out"))

    result = fetch_robots_txt("https://example.com/page", opener=opener)

    assert result.status == "fetch_error"
    assert result.error_kind == "TimeoutError"
    assert result.to_cache_json()["body_present"] is False
