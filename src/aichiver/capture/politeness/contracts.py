"""Outbound throttle outcome shared by the HTTP client and package defaults."""

from __future__ import annotations


class RateLimitDeferred(RuntimeError):
    """A request must be rescheduled because of pacing or an exhausted quota."""

    def __init__(self, apex_hostname: str, retry_after_seconds: float, cost: int) -> None:
        self.apex_hostname = apex_hostname
        self.retry_after_seconds = retry_after_seconds
        self.cost = cost
        super().__init__(
            f"apex {apex_hostname} is rate limited for {retry_after_seconds:.6f} seconds "
            f"at cost {cost}"
        )

    def __reduce__(self):
        return (type(self), (self.apex_hostname, self.retry_after_seconds, self.cost))


__all__ = ["RateLimitDeferred"]
