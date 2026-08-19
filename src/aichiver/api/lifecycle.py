"""FastAPI lifecycle over an already composed runtime graph."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import FastAPI

from aichiver.api.background import (
    BackgroundMaintenanceService,
    maintenance_lifespan,
)
from aichiver.api.runtime import ApiRuntime


@dataclass(frozen=True, slots=True)
class ApiRuntimeBindings:
    frontend: object | None = None
    package_render: object | None = None
    background_maintenance: BackgroundMaintenanceService | None = None


RuntimeBindingFactory = Callable[[ApiRuntime], ApiRuntimeBindings]


def api_lifespan(
    *,
    runtime: ApiRuntime,
    binding_factory: RuntimeBindingFactory,
):
    if not callable(binding_factory):
        raise TypeError("binding_factory must be callable")

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        await runtime.start()
        try:
            bindings = binding_factory(runtime)
            if not isinstance(bindings, ApiRuntimeBindings):
                raise TypeError("binding factory must return ApiRuntimeBindings")
            app.state.site_ai_frontend = bindings.frontend
            app.state.site_ai_package_render = bindings.package_render
            app.state.background_maintenance_service = (
                bindings.background_maintenance
            )
            if bindings.background_maintenance is None:
                yield
            else:
                async with maintenance_lifespan(bindings.background_maintenance):
                    yield
        finally:
            await runtime.stop()

    return lifespan


__all__ = [
    "ApiRuntimeBindings",
    "RuntimeBindingFactory",
    "api_lifespan",
]
