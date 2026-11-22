"""Run SDK functions against in-process fakes of the host's registered functions."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
import asyncio
import inspect
from types import SimpleNamespace

from site_package_sdk.rpc import Call, bind_call, bind_client


class FakeHost:
    """Answer SDK requests by name and record every request."""

    def __init__(self, handlers: Mapping[str, Callable[..., object]]) -> None:
        self.handlers = dict(handlers)
        self.calls: list[tuple[str, tuple, dict]] = []

    def call(self, name: str, /, *args: object, **kwargs: object) -> object:
        self.calls.append((name, args, kwargs))
        return self.handlers[name](*args, **kwargs)

    async def acall(self, name, /, *args, **kwargs):
        return self.call(name, *args, **kwargs)

    def names(self) -> list[str]:
        return [name for name, _args, _kwargs in self.calls]


def capabilities(**owners: object) -> dict[str, Callable[..., object]]:
    """Expose each owner's public methods as ``owner.method`` host functions."""
    return {
        f"{owner}.{name}": getattr(target, name)
        for owner, target in owners.items()
        for name in dir(target)
        if not name.startswith("_") and callable(getattr(target, name))
    }


@contextmanager
def sdk_call(
    handlers: Mapping[str, Callable[..., object]] | None = None,
    *,
    package_id: int = 1,
    scratch: Path = Path("/tmp"),
    resources: Path = Path("/tmp"),
    deadline: float | None = None,
) -> Iterator[FakeHost]:
    """Make one package call current with ``handlers`` as its host functions."""
    host = FakeHost(handlers or {})
    bind_client(host)
    try:
        with bind_call(Call(1, package_id, scratch, resources, deadline)):
            yield host
    finally:
        bind_client(None)


def run(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


def analysis_context(*, learning=None):
    """A page-analysis context over SDK host calls; ``learning`` replaces the host learning capability."""
    from aichiver.packages.cell import RunCancellation
    from site_package_sdk import archive, learning as sdk_learning, urls
    host_urls = SimpleNamespace(
        submit_identified_links=lambda pairs: urls.submit_discovered(tuple(link for link, _ in pairs)),
        stage_page_prediction=urls.stage_page_prediction,
    )
    return SimpleNamespace(archive=archive, learning=sdk_learning if learning is None else learning, urls=host_urls,
                           cancellation=RunCancellation(),
                           stages=SimpleNamespace(call=lambda method, invoke: invoke()))
