from __future__ import annotations

from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser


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
