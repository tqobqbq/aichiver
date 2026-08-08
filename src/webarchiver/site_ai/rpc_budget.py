"""One invocation-wide authored RPC byte budget."""

from __future__ import annotations

from threading import Lock


class RpcLimitExceeded(RuntimeError):
    """The invocation exhausted its authored RPC byte allowance."""


class InvocationRpcBudget:
    def __init__(self, limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("rpc_bytes must be a positive integer")
        self.limit = limit
        self._used = 0
        self._lock = Lock()

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return self.limit - self._used

    def consume(self, size: int) -> None:
        with self._lock:
            if (
                isinstance(size, bool)
                or not isinstance(size, int)
                or size < 0
                or self._used + size > self.limit
            ):
                raise RpcLimitExceeded("invocation exceeded its rpc_bytes limit")
            self._used += size


__all__ = ["InvocationRpcBudget", "RpcLimitExceeded"]
