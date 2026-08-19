from __future__ import annotations


_MAX_LOAD_SETTLE_MS = 2_000
_POST_LOAD_SETTLE_MS = 250


def navigate_once(page, url: str, *, timeout_ms: int):
    """Navigate once, then use only bounded waits before reading the live DOM."""

    response = None
    try:
        response = page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=int(timeout_ms),
        )
    except Exception as exc:
        if not is_playwright_timeout(exc):
            raise
    settle_page(page, timeout_ms=timeout_ms)
    return response


def settle_page(page, *, timeout_ms: int) -> None:
    """Give load handlers a short bounded window; polling must never gate us."""

    bounded_timeout_ms = max(1, min(int(timeout_ms), _MAX_LOAD_SETTLE_MS))
    try:
        page.wait_for_load_state("load", timeout=bounded_timeout_ms)
    except Exception as exc:
        if not is_playwright_timeout(exc):
            raise
    page.wait_for_timeout(min(bounded_timeout_ms, _POST_LOAD_SETTLE_MS))


def is_playwright_timeout(exc: BaseException) -> bool:
    # Importing Playwright's concrete exception at module import time would
    # break the requests fallback when Playwright is not installed.
    return type(exc).__name__ == "TimeoutError"


__all__ = ["navigate_once", "settle_page"]
