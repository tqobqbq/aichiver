from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias


LifecycleState: TypeAlias = Literal[
    "new",
    "building",
    "ready",
    "stopping",
    "stopped",
    "unavailable",
]
PlaneName: TypeAlias = Literal[
    "execution",
    "learning",
    "governance",
    "authoring",
]


@dataclass(frozen=True, slots=True)
class RuntimeStatus:
    plane: PlaneName
    state: LifecycleState
    available: bool
    ready: bool
    degraded: bool = False
    disabled: bool = False
    error_kind: str | None = None

    def __post_init__(self) -> None:
        if self.ready and not self.available:
            raise ValueError("a ready runtime must be available")
        if self.disabled and self.ready:
            raise ValueError("a disabled runtime cannot be ready")
        if self.error_kind is not None and (
            not self.error_kind.isidentifier() or len(self.error_kind) > 80
        ):
            raise ValueError("runtime error_kind must be a bounded identifier")

    def to_dict(self) -> dict[str, object]:
        return {
            "plane": self.plane,
            "state": self.state,
            "available": self.available,
            "ready": self.ready,
            "degraded": self.degraded,
            "disabled": self.disabled,
            "error_kind": self.error_kind,
        }


def safe_error_kind(error: object) -> str | None:
    if error is None:
        return None
    name = type(error).__name__
    return name if name.isidentifier() and len(name) <= 80 else "RuntimeError"


__all__ = [
    "LifecycleState",
    "PlaneName",
    "RuntimeStatus",
    "safe_error_kind",
]

