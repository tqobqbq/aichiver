from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Iterator

from sqlalchemy.orm import Session

from webarchiver.script_runtime.url_pool import UrlOperationPool
from webarchiver.settings import get_settings


@dataclass(slots=True)
class ScriptRuntime:
    db: Session
    script_id: int
    script_path: str
    scripts_root: Path
    route_resolver: object
    url_pool: UrlOperationPool = field(default_factory=lambda: _default_url_pool())
    call_stack: tuple[tuple[str, str, str], ...] = ()
    max_route_depth: int = 16
    transaction_depth: int = 0

    def child(self, *, script_id: int, script_path: str, action: str, url: str) -> "ScriptRuntime":
        frame = (action, url, script_path)
        if frame in self.call_stack:
            raise RuntimeError(f"recursive script route detected for {url}")
        if len(self.call_stack) >= self.max_route_depth:
            raise RuntimeError("script route depth exceeded")
        return replace(
            self,
            script_id=script_id,
            script_path=script_path,
            call_stack=(*self.call_stack, frame),
            transaction_depth=self.transaction_depth + 1,
        )


_CURRENT_RUNTIME: ContextVar[ScriptRuntime | None] = ContextVar(
    "webarchiver_script_runtime",
    default=None,
)


def current_runtime() -> ScriptRuntime:
    runtime = _CURRENT_RUNTIME.get()
    if runtime is None:
        raise RuntimeError("script API called outside a bound script runtime")
    return runtime


@contextmanager
def bind_runtime(runtime: ScriptRuntime) -> Iterator[ScriptRuntime]:
    token = _CURRENT_RUNTIME.set(runtime)
    try:
        yield runtime
    finally:
        _CURRENT_RUNTIME.reset(token)


def _default_url_pool() -> UrlOperationPool:
    settings = get_settings()
    return UrlOperationPool(
        max_rows=settings.script_url_buffer_max_rows,
        max_bytes=settings.script_url_buffer_max_bytes,
        max_delay_seconds=settings.script_url_buffer_max_delay_ms / 1000.0,
        read_cache_entries=settings.script_url_read_cache_entries,
        read_cache_bytes=settings.script_url_read_cache_max_bytes,
        read_ttl_seconds=settings.script_url_read_cache_ttl_seconds,
    )


__all__ = ["ScriptRuntime", "bind_runtime", "current_runtime"]
