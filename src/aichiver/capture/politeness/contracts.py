"""Outbound throttle outcome shared by the HTTP client and package defaults."""

from __future__ import annotations


class RateLimitDeferred(RuntimeError):
    """A top-level request was deferred by an exhausted throttle window."""

    def __init__(self, apex_hostname: str, retry_after_seconds: float, cost: int, sent_count: int = 0) -> None:
        self.apex_hostname = apex_hostname
        self.retry_after_seconds = retry_after_seconds
        self.cost = cost
        self.sent_count = sent_count
        super().__init__(
            f"apex {apex_hostname} is rate limited for {retry_after_seconds:.6f} seconds "
            f"at cost {cost} after {sent_count} started transport attempt(s)"
        )

    def __reduce__(self):
        return (type(self), (self.apex_hostname, self.retry_after_seconds, self.cost, self.sent_count))


__all__ = ["RateLimitDeferred"]
