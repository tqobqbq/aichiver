"""Narrow runtime contract consumed by the HTTP adapter."""

from __future__ import annotations

from typing import Protocol


class ApiRuntime(Protocol):
    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def require_execution(self) -> object: ...

    def require_governance(self) -> object: ...

    def require_authoring(self) -> object: ...

    def status_snapshot(self) -> dict[str, object]: ...

    def authoring_preflight_snapshot(self) -> dict[str, object]: ...


__all__ = ["ApiRuntime"]
