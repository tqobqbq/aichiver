"""Transport-independent values returned by domain use cases."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum


class DomainStatus(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    BANNED = "banned"


@dataclass(frozen=True, slots=True)
class DomainView:
    id: int
    apex_hostname: str
    status: DomainStatus
    site_ai_package_id: int
    pending_site_ai_package_id: int | None
    site_ai_package_waiting: bool
    route_state: str
    success_count: int
    failure_count: int
    automatic_authoring_count: int
    score: int
    next_threshold: int | None


@dataclass(frozen=True, slots=True)
class DomainCaptureView:
    source: str
    capture_id: int
    final_url: str
    http_status: int | None
    capture_second: int


@dataclass(frozen=True, slots=True)
class DomainCapturePage:
    domain: DomainView
    entries: tuple[DomainCaptureView, ...]
    next_positions: Mapping[str, int]
    has_more: bool


__all__ = [
    "DomainCapturePage",
    "DomainCaptureView",
    "DomainStatus",
    "DomainView",
]
