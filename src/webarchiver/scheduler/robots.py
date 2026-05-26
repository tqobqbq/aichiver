from __future__ import annotations

from dataclasses import dataclass
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

DEFAULT_ROBOTS_USER_AGENT = "WebArchiverBot"
DEFAULT_ROBOTS_FETCH_TIMEOUT_SECONDS = 10.0
DEFAULT_ROBOTS_FETCH_MAX_BYTES = 512 * 1024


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


@dataclass(frozen=True, slots=True)
class RobotsFetchResult:
    target_url: str
    robots_url: str
    status: str
    status_code: int | None = None
    body: str | None = None
    error_kind: str | None = None

    def to_cache_json(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "target_url": self.target_url,
            "robots_url": self.robots_url,
            "status": self.status,
            "status_code": self.status_code,
            "error_kind": self.error_kind,
            "body_present": bool(self.body),
        }
        return payload


def is_allowed_by_robots(target_url: str, user_agent: str = DEFAULT_ROBOTS_USER_AGENT) -> bool:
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
    user_agent: str = DEFAULT_ROBOTS_USER_AGENT,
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


def fetch_robots_txt(
    target_url: str,
    *,
    user_agent: str = DEFAULT_ROBOTS_USER_AGENT,
    timeout_seconds: float = DEFAULT_ROBOTS_FETCH_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_ROBOTS_FETCH_MAX_BYTES,
    opener: object | None = None,
) -> RobotsFetchResult:
    robots_url = _robots_url_for_target(target_url)
    if max_bytes < 1:
        raise ValueError("max_bytes must be >= 1")
    request = urllib_request.Request(robots_url, headers={"User-Agent": user_agent})
    open_fn = getattr(opener, "open", None) if opener is not None else urllib_request.urlopen
    if not callable(open_fn):
        raise RuntimeError("opener must expose open()")
    try:
        response = open_fn(request, timeout=timeout_seconds)
        with response:
            status_code = int(getattr(response, "status", 200) or 200)
            raw = response.read(max_bytes + 1)
    except urllib_error.HTTPError as exc:
        if exc.code == 404:
            return RobotsFetchResult(
                target_url=target_url,
                robots_url=robots_url,
                status="not_found",
                status_code=int(exc.code),
            )
        return RobotsFetchResult(
            target_url=target_url,
            robots_url=robots_url,
            status="http_error",
            status_code=int(exc.code),
            error_kind="HTTPError",
        )
    except Exception as exc:
        return RobotsFetchResult(
            target_url=target_url,
            robots_url=robots_url,
            status="fetch_error",
            error_kind=type(exc).__name__,
        )

    if status_code == 404:
        return RobotsFetchResult(
            target_url=target_url,
            robots_url=robots_url,
            status="not_found",
            status_code=status_code,
        )
    if not 200 <= status_code <= 299:
        return RobotsFetchResult(
            target_url=target_url,
            robots_url=robots_url,
            status="http_error",
            status_code=status_code,
            error_kind="HTTPStatus",
        )
    body = raw[:max_bytes].decode("utf-8", errors="replace")
    return RobotsFetchResult(
        target_url=target_url,
        robots_url=robots_url,
        status="fetched",
        status_code=status_code,
        body=body,
    )


def _robots_url_for_target(target_url: str) -> str:
    parsed = urlparse(target_url)
    return f"{parsed.scheme}://{parsed.netloc}/robots.txt"
