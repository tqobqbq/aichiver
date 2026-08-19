"""PostgreSQL gate control-plane value objects and errors."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.execution_gates.gates.contracts import GateBackendError


@dataclass(frozen=True, slots=True)
class ExecutionLatchSnapshot:
    """Durable admission state owned only by the private control role."""

    poisoned: bool
    epoch: int


@dataclass(frozen=True, slots=True)
class ControlPlaneRolePolicy:
    """Expected private owner and roles that must never inherit its power."""

    owner_role: str
    denied_roles: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.owner_role or not isinstance(self.owner_role, str):
            raise ValueError("control-plane owner role must be a non-empty string")
        if (
            not isinstance(self.denied_roles, tuple)
            or any(not isinstance(role, str) or not role for role in self.denied_roles)
            or len(self.denied_roles) != len(set(self.denied_roles))
            or self.owner_role in self.denied_roles
        ):
            raise ValueError("control-plane denied roles must be unique role names")


class GateReleaseError(GateBackendError):
    """A lease could not prove that its control connection was discarded."""


__all__ = [
    "ControlPlaneRolePolicy",
    "ExecutionLatchSnapshot",
    "GateReleaseError",
]
