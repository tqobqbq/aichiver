"""Immutable route-admission decisions and state contracts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, Protocol, TypeVar


RuntimeSnapshotT_co = TypeVar("RuntimeSnapshotT_co", covariant=True)


class RouteDecision(StrEnum):
    RUN = "run"
    CANCELLED = "cancelled"
    MAINTENANCE = "maintenance"
    INDETERMINATE = "indeterminate"


class RouteReason(StrEnum):
    READY = "ready"
    GLOBAL_GATE_BUSY = "global_gate_busy"
    GLOBAL_GATE_FAILED = "global_gate_failed"
    EXECUTION_QUARANTINED = "execution_quarantined"
    STATE_READ_FAILED = "state_read_failed"
    INVALID_STATE = "invalid_state"
    APEX_WAITING = "apex_waiting"
    PACKAGE_NOT_ACTIVE = "package_not_active"
    SNAPSHOT_UNAVAILABLE = "snapshot_unavailable"
    PACKAGE_GATE_BUSY = "package_gate_busy"
    PACKAGE_GATE_FAILED = "package_gate_failed"
    CURRENT_CHANGED = "current_changed"
    SNAPSHOT_CHANGED = "snapshot_changed"


@dataclass(frozen=True, slots=True)
class RouteState(Generic[RuntimeSnapshotT_co]):
    """One complete, reliable read of the current immutable route."""

    apex_id: int
    current_package_id: int
    pending_package_id: int | None
    waiting: bool
    package_status: str
    runtime_revision: str | None
    runtime_snapshot: RuntimeSnapshotT_co | None


class RouteStateReader(Protocol[RuntimeSnapshotT_co]):
    def read(self, apex_id: int) -> RouteState[RuntimeSnapshotT_co]: ...


__all__ = [
    "RouteDecision",
    "RouteReason",
    "RouteState",
    "RouteStateReader",
]
