"""Import one package source inside its Cell and dispatch calls to its fixed entries."""

from __future__ import annotations

import importlib
import importlib.util
import asyncio
import inspect
import sys
from collections.abc import Callable
from types import ModuleType

from site_package_sdk import PeriodicResult

from aichiver.packages.contracts import Invocation, PackageContractError
from aichiver.packages.source.contracts import RuntimeSnapshot

_NAMESPACE = "_aichiver_package"


class PackageLoader:
    def __init__(self, snapshot: RuntimeSnapshot) -> None:
        self.root = snapshot.source
        spec = importlib.util.spec_from_loader(_NAMESPACE, loader=None, is_package=True)
        spec.submodule_search_locations = [str(self.root)]
        sys.modules[_NAMESPACE] = importlib.util.module_from_spec(spec)
        self.router = self._load("router")
        if not callable(getattr(self.router, "select", None)):
            raise PackageContractError("router.py must define select(url, function_name, kwargs)")
        self.concurrency = getattr(self.router, "PROCESS_URL_CONCURRENCY", 1)
        if type(self.concurrency) is not int or self.concurrency < 1:
            raise PackageContractError("PROCESS_URL_CONCURRENCY must be a positive integer")

    async def invoke(self, invocation: Invocation, *, on_phase: Callable[[str], None] | None = None) -> object:
        if invocation.entry == "lifecycle":
            lifecycle = self._load("lifecycle")
            if invocation.function_name not in {"prepare", "validate", "preview"}:
                raise PackageContractError("unknown lifecycle dispatch")
            run_trial = invocation.function_name in {"validate", "preview"}
            if run_trial:
                for name in ("periodic", "frontend"):
                    if (self.root / f"{name}.py").exists():
                        self._load(name)
            if on_phase is not None:
                on_phase("prepare")
            if await _invoke(lifecycle.prepare) is not None:
                raise PackageContractError("lifecycle.prepare must return None")
            if run_trial:
                if on_phase is not None:
                    on_phase("trial")
                if await _invoke(lifecycle.trial) is not None:
                    raise PackageContractError("lifecycle.trial must return None")
                if on_phase is not None and invocation.function_name == "validate":
                    on_phase("rollback")
            return None
        if invocation.entry == "router":
            return await _invoke(self.router.select, invocation.url, invocation.function_name, dict(invocation.kwargs))
        if invocation.entry == "admission":
            return await self.admit(invocation.kwargs["urls"])
        result = await _invoke(getattr(self._load(invocation.entry), invocation.function_name), **invocation.kwargs)
        if invocation.entry == "periodic" and result is not None and type(result) is not PeriodicResult:
            raise PackageContractError("periodic function must return None or PeriodicResult")
        return result

    async def admit(self, urls: list[str]) -> list[bool]:
        decisions = [await _invoke(self.router.select, url, "can_admit_url", {"url": url}) for url in urls]
        if any(type(value) is not bool for value in decisions):
            raise PackageContractError("can_admit_url must return exact bool")
        return decisions

    @staticmethod
    def _load(name: str) -> ModuleType:
        return importlib.import_module(f"{_NAMESPACE}.{name}")


__all__ = ["PackageLoader"]


async def _invoke(function, *args, **kwargs):
    if inspect.iscoroutinefunction(function):
        return await function(*args, **kwargs)
    worker = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        result = await asyncio.shield(worker)
    except asyncio.CancelledError:
        # A cancelled Future does not stop a synchronous Python thread. Keep
        # the invocation alive until it exits or the host retires this Cell.
        await worker
        raise
    return await result if inspect.isawaitable(result) else result
