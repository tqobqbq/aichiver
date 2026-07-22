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
class RecordedCapture:
    """One platform-stored capture, observed at the store primitive.

    The platform's own channel for "what did this script frame capture":
    execute_with_script and site_ai execution read it from the runtime
    instead of parsing the script's (free-form) return value. ``result`` is
    the platform-side evidence dict (capture identity, content type,
    discovery counts, codec assert, escalation outcome).
    """

    kind: str
    id: int
    result: dict = field(default_factory=dict)
    record_view: dict | None = None


@dataclass(slots=True)
class ScriptRuntime:
    db: Session
    script_id: int
    script_path: str
    scripts_root: Path
    route_resolver: object
    url_pool: UrlOperationPool = field(default_factory=lambda: _default_url_pool())
    # One process-local, thread-safe limiter is shared by parent/child script
    # frames. A spawned plan process builds its own empty singleton by design.
    rate_limiter: object = field(default_factory=lambda: _default_rate_limiter())
    call_stack: tuple[tuple[str, str, str], ...] = ()
    max_route_depth: int = 16
    transaction_depth: int = 0
    # Plan runners set this so convenience capture helpers join the outer
    # scheduler transaction instead of committing independently.
    defer_commit: bool = False
    captures: list[RecordedCapture] = field(default_factory=list)
    # A caller can disable URL discovery for one capture execution while
    # retaining the normal fetch/store path.  This policy lives on the
    # runtime rather than the HTTP request spec so transport providers never
    # see scheduling strategy as request data.
    discovery_enabled: bool = True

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
            captures=[],  # per-frame sink: a child's captures are its own
        )

    def record_capture(self, capture: RecordedCapture) -> None:
        self.captures.append(capture)

    def primary_capture(self) -> RecordedCapture | None:
        return self.captures[-1] if self.captures else None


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


def _default_rate_limiter():
    from webarchiver.capture.politeness import apex_throttle

    return apex_throttle()


__all__ = ["RecordedCapture", "ScriptRuntime", "bind_runtime", "current_runtime"]
