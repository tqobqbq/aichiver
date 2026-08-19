"""Backend contracts for execution gates."""

from __future__ import annotations

from typing import Protocol, Self

from aichiver.execution_gates.gates.models import GateFence, GateKey, GateMode


class GateBackendError(RuntimeError):
    """A gate control-lane operation did not have a reliable outcome."""


class GateLease(Protocol):
    """One acquired gate mode, released explicitly or as a context manager."""

    @property
    def key(self) -> GateKey: ...

    @property
    def mode(self) -> GateMode: ...

    @property
    def released(self) -> bool: ...

    @property
    def fencing_token(self) -> int | None: ...

    @property
    def fence(self) -> GateFence | None: ...

    @property
    def backend_pid(self) -> int | None: ...

    def assert_held(self) -> None: ...

    def release(self) -> None: ...

    def __enter__(self) -> Self: ...

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None: ...


class GateBackend(Protocol):
    """Cross-process gate backend required by route admission."""

    def try_acquire_shared(self, key: GateKey) -> GateLease | None: ...

    def acquire_exclusive(
        self,
        key: GateKey,
        *,
        timeout: float | None = None,
    ) -> GateLease | None: ...


__all__ = ["GateBackend", "GateBackendError", "GateLease"]
