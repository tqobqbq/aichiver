from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser


@dataclass(frozen=True, slots=True)
class RobotsPolicyResult:
    target_url: str
    robots_url: str
    user_agent: str
    allowed: bool
    crawl_delay_seconds: int | None = None
    request_rate: dict[str, int] | None = None
    source: str = "robots_body"

    def to_evidence_json(self) -> dict[str, object]:
        return {
            "target_url": self.target_url,
            "robots_url": self.robots_url,
            "user_agent": self.user_agent,
            "allowed": self.allowed,
            "crawl_delay_seconds": self.crawl_delay_seconds,
            "request_rate": dict(self.request_rate) if self.request_rate is not None else None,
            "source": self.source,
        }


def is_allowed_by_robots(target_url: str, user_agent: str = "WebArchiverBot") -> bool:
    parsed = urlparse(target_url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    parser = RobotFileParser()
    parser.set_url(robots_url)
    try:
        parser.read()
    except Exception:
        return True
    return parser.can_fetch(user_agent, target_url)


def evaluate_robots_policy(
    target_url: str,
    robots_body: bytes | str,
    *,
    user_agent: str = "WebArchiverBot",
) -> RobotsPolicyResult:
    parser = RobotFileParser()
    robots_url = _robots_url_for_target(target_url)
    parser.set_url(robots_url)
    text = robots_body.decode("utf-8", errors="replace") if isinstance(robots_body, bytes) else robots_body
    parser.parse(text.splitlines())
    request_rate = parser.request_rate(user_agent)
    return RobotsPolicyResult(
        target_url=target_url,
        robots_url=robots_url,
        user_agent=user_agent,
        allowed=parser.can_fetch(user_agent, target_url),
        crawl_delay_seconds=parser.crawl_delay(user_agent),
        request_rate=(
            {"requests": int(request_rate.requests), "seconds": int(request_rate.seconds)}
            if request_rate is not None
            else None
        ),
    )


def _robots_url_for_target(target_url: str) -> str:
    parsed = urlparse(target_url)
    return f"{parsed.scheme}://{parsed.netloc}/robots.txt"
