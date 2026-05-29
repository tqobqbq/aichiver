from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from webarchiver.scheduler.robots import evaluate_robots_policy


def evidence_for_item(
    *,
    target_url: str,
    apex_domain: Any,
    robots_policy: dict[str, object],
) -> dict[str, object]:
    split = urlsplit(target_url)
    base_evidence = {
        "status": "not_evaluated",
        "target_url": target_url,
        "robots_url": f"{split.scheme}://{split.netloc}/robots.txt",
        "policy": dict(robots_policy),
        "missing": ["robots_body_not_available"],
    }
    notes = getattr(apex_domain, "notes_json", None)
    if not isinstance(notes, dict):
        return base_evidence
    robots_body = notes.get("robots_txt_body")
    if not isinstance(robots_body, str) or not robots_body.strip():
        return base_evidence
    result = evaluate_robots_policy(target_url, robots_body)
    return {
        "status": "allowed" if result.allowed else "disallowed",
        "target_url": target_url,
        "robots_url": result.robots_url,
        "policy": dict(robots_policy),
        "source": "apex_domain.notes_json.robots_txt_body",
        "result": result.to_evidence_json(),
    }


def next_eligible_at(
    robots_policy_evidence: dict[str, object],
    *,
    latest_attempt_in_window: datetime | None,
    domain_attempted_at: tuple[datetime, ...],
    now: datetime,
    robots_policy: dict[str, object],
) -> tuple[datetime, tuple[str, ...]] | None:
    result = robots_policy_evidence.get("result")
    if not isinstance(result, dict):
        return None
    candidates: list[tuple[datetime, str]] = []
    if robots_policy.get("respect_crawl_delay") is True and latest_attempt_in_window is not None:
        delay = result.get("crawl_delay_seconds")
        if isinstance(delay, int) and delay > 0:
            next_eligible = latest_attempt_in_window + timedelta(seconds=delay)
            if next_eligible > now:
                candidates.append((next_eligible, "robots-crawl-delay"))
    if robots_policy.get("respect_request_rate") is True:
        request_rate = result.get("request_rate")
        if isinstance(request_rate, dict):
            requests = request_rate.get("requests")
            seconds = request_rate.get("seconds")
            if isinstance(requests, int) and isinstance(seconds, int) and requests > 0 and seconds > 0:
                window = timedelta(seconds=seconds)
                attempts_in_window = tuple(
                    attempted
                    for attempted in domain_attempted_at
                    if attempted <= now and now - attempted <= window
                )
                if len(attempts_in_window) >= requests:
                    limiting_attempt = attempts_in_window[requests - 1]
                    next_eligible = limiting_attempt + window
                    if next_eligible > now:
                        candidates.append((next_eligible, "robots-request-rate"))
    if not candidates:
        return None
    next_eligible = max(candidate for candidate, _reason in candidates)
    return next_eligible, tuple(reason for _next_eligible, reason in candidates)
